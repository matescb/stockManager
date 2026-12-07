"""MCP tools for a category's CAD defaults — the MCP twin of
`PATCH /api/categories/{id}` (`default_symbol_id`) and
`/api/categories/{id}/package-footprints`.

A part with no symbol or footprint of its own inherits them from its
category tree (`domain/eda/cad_defaults.py`, ADR-0037): the nearest
category's hosted default symbol, and the footprint the nearest
category maps the part's `package` spec to. These tools read and set
those two inputs. Validation, workspace checks and the stored package
spelling live in `domain/categories/cad.py`, shared with REST; every
change writes the same audit row its REST twin does.
"""
from __future__ import annotations

from typing import Any
from uuid import UUID

from fastapi import status
from sqlalchemy import select

from app.core.errors import ErrorCodes, raise_http
from app.domain.categories import cad as category_cad
from app.domain.categories import service as categories_service
from app.domain.categories.schemas import PartCategoryPatch
from app.domain.eda import cad_defaults
from app.domain.eda.models import EdaFootprint, EdaSymbol
from app.mcp.principal import Caller
from app.mcp.tools._registry import tool
from app.mcp.tools._shared import audit, compact, resolve_category_ref, sid

# The categories router's write ceiling (`api/routes/categories.py`).
_CATEGORY_RATE = "30/minute"


def _entry_id(caller: Caller, Model: type, ref: str, label: str) -> UUID:
    """A hosted symbol / footprint by id or exact ACTIVE name. A foreign
    or unknown id is passed on and 404s in `get_entry`, like REST."""
    try:
        return UUID(ref)
    except ValueError:
        pass
    row_id = caller.db.execute(
        select(Model.id)
        .where(Model.workspace_id == caller.ws.id)
        .where(Model.name == ref)
        .where(Model.archived_at.is_(None))
    ).scalar_one_or_none()
    if row_id is None:
        code = (
            ErrorCodes.EDA_SYMBOL_NOT_FOUND
            if Model is EdaSymbol
            else ErrorCodes.EDA_FOOTPRINT_NOT_FOUND
        )
        raise_http(
            status.HTTP_404_NOT_FOUND,
            code,
            f"no active hosted {label} named {ref!r} in this workspace",
        )
    return row_id


def _cad_view(caller: Caller, category) -> dict[str, Any]:
    defaults = cad_defaults.load(
        caller.db,
        workspace_id=caller.ws.id,
        categories=[category],
        need_symbols=True,
        need_packages=False,
    )
    effective = defaults.symbol(category.id)
    own_symbol = None
    if category.default_symbol_id is not None:
        own_symbol = caller.db.execute(
            select(EdaSymbol)
            .where(EdaSymbol.workspace_id == caller.ws.id)
            .where(EdaSymbol.id == category.default_symbol_id)
        ).scalar_one_or_none()
    entries = category_cad.package_entries(caller.db, ws=caller.ws, category=category)
    return compact(
        {
            "id": sid(category.id),
            "name": category.name,
            "slug": category.library_slug,
            "default_symbol_id": sid(category.default_symbol_id),
            "default_symbol_name": own_symbol.name if own_symbol else None,
            "default_symbol_archived": (
                own_symbol.archived_at is not None if own_symbol else None
            ),
            "default_symbol_ref": category.default_symbol_ref,
            "default_footprint_ref": category.default_footprint_ref,
            "symbol_source": effective.source,
            "symbol_ref_resolved": effective.ref,
            "symbol_inherited_from": (
                sid(effective.category_id)
                if effective.category_id not in (None, category.id)
                else None
            ),
            "package_footprints": [entry.as_dict() for entry in entries],
        }
    )


@tool()
def get_category_cad(caller: Caller, category: str) -> dict[str, Any]:
    """A category's KiCad defaults: its hosted default symbol and its
    package -> footprint map.

    Args:
        category: The category's id, exact name, or slug, from
            `list_categories`.

    Parts in the category (and below it) that have no symbol or
    footprint of their own inherit these. `symbol_source` /
    `symbol_ref_resolved` say what a part filed here with no symbol of
    its own gets — `category` (a hosted symbol, here or on an ancestor,
    see `symbol_inherited_from`), `category_text` (a KiCad library ref)
    or `none`. `package_footprints` lists the category's own entries,
    then inherited ones (`inherited: true`) for packages no nearer
    category maps; each names the footprint and the KiCad ref it is
    served as. Capacitors and resistors keep separate maps on purpose:
    each class has its own footprint and 3D body even where pads match.
    """
    row = resolve_category_ref(caller, category)
    return _cad_view(caller, row)


@tool(writes=True, rate=_CATEGORY_RATE)
def set_category_default_symbol(
    caller: Caller, category: str, symbol: str | None
) -> dict[str, Any]:
    """Set (or clear) the hosted symbol a category's parts inherit.

    Args:
        category: The category's id, exact name, or slug.
        symbol: A hosted symbol's id or exact name (see `get_part_eda`
            or the upload result), or null to clear it — the category
            then falls back to its `default_symbol_ref` text and to its
            ancestors.

    Every part in the category, and in subcategories that name no symbol
    of their own, uses it unless the part has its own symbol. Only set
    it on a category whose parts all draw with the same symbol (a leaf
    such as Ceramic or Electrolytic, never a root that mixes polarised
    and non-polarised parts). Refusals: `eda_symbol.not_found`,
    `eda.archived`, `category.not_found`. Returns `get_category_cad`.
    """
    row = resolve_category_ref(caller, category)
    symbol_id = _entry_id(caller, EdaSymbol, symbol, "symbol") if symbol else None
    payload = PartCategoryPatch(default_symbol_id=symbol_id)
    updated = categories_service.update_category(
        caller.db,
        ws=caller.ws,
        category_id=row.id,
        user_id=caller.user.id,
        payload=payload,
    )
    audit(
        caller,
        action="category.updated",
        target_type="part_category",
        target_id=updated.id,
        comment="fields=default_symbol_id",
    )
    return _cad_view(caller, updated)


@tool(writes=True, rate=_CATEGORY_RATE)
def set_category_package_footprint(
    caller: Caller, category: str, package: str, footprint: str
) -> dict[str, Any]:
    """Map a package code to a hosted footprint on one category.

    Args:
        category: The category's id, exact name, or slug.
        package: One package code, e.g. "0402", "SOD-123F", "SOT-23-5".
            Stored normalised: "0402 (1005 Metric)" becomes "0402". A
            list ("DO-214AC, SMA") is refused with
            `category.package_invalid`.
        footprint: A hosted footprint's id or exact name.

    A part in this category (or below it) with no footprint of its own
    whose `package` spec normalises to this code gets this footprint.
    Map each class on its own category — a capacitor 0402 and a
    resistor 0402 are different footprints with different 3D bodies.
    Re-pointing an existing code replaces it. Refusals:
    `eda_footprint.not_found`, `eda.archived`, `category.archived`.
    Returns `get_category_cad`.
    """
    row = resolve_category_ref(caller, category)
    target = category_cad.active_category(caller.db, ws=caller.ws, category_id=row.id)
    code = category_cad.normalized_package(package)
    mapping, fp, outcome = category_cad.set_package_footprint(
        caller.db,
        ws=caller.ws,
        category=target,
        package=code,
        footprint_id=_entry_id(caller, EdaFootprint, footprint, "footprint"),
        user_id=caller.user.id,
    )
    if outcome != "unchanged":
        audit(
            caller,
            action="category.package_footprint_set",
            target_type="part_category",
            target_id=target.id,
            comment=f"package={code} footprint_id={fp.id} {outcome}",
        )
    return {**_cad_view(caller, target), "package": mapping.package, "outcome": outcome}


@tool(writes=True, rate=_CATEGORY_RATE)
def remove_category_package_footprint(
    caller: Caller, category: str, package: str
) -> dict[str, Any]:
    """Remove one category's own package -> footprint entry.

    Args:
        category: The category's id, exact name, or slug.
        package: The package code to remove, e.g. "0402".

    Parts here then fall back to an ancestor's entry for the same code,
    if any, else to the category's `default_footprint_ref`. An inherited
    entry cannot be removed here — remove it on the category that
    defines it (`category_id` in `get_category_cad`). Refusal:
    `category.package_footprint_not_found`. Returns `get_category_cad`.
    """
    row = resolve_category_ref(caller, category)
    target = category_cad.active_category(caller.db, ws=caller.ws, category_id=row.id)
    code = category_cad.normalized_package(package)
    removed = category_cad.remove_package_footprint(
        caller.db, ws=caller.ws, category=target, package=code
    )
    audit(
        caller,
        action="category.package_footprint_removed",
        target_type="part_category",
        target_id=target.id,
        comment=f"package={code} footprint_id={removed.footprint_id}",
    )
    return _cad_view(caller, target)
