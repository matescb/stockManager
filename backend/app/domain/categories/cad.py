"""A category's CAD defaults: its hosted default symbol and package map.

The two inputs `domain/eda/cad_defaults.py` resolves a part's symbol and
footprint from when the part has none of its own (ADR-0037):

* `part_categories.default_symbol_id` (alembic 0092) — written through
  the category PATCH / POST, validated here by `assert_default_symbol`;
* `category_package_footprints` (alembic 0093) — `package code ->
  hosted footprint`, per category, read and written here.

Workspace isolation is in code (ADR-0002) and backed by the 0092 / 0093
triggers: every id taken from a request goes through `get_entry` /
`get_category`, which 404 on a foreign id exactly as on a missing one.
Writes `flush()` only; the route's session owns the commit, and the route
writes the audit row.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any
from uuid import UUID

from fastapi import status
from sqlalchemy import and_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, aliased

from app.core.errors import ErrorCodes, raise_http
from app.core.time import utcnow
from app.domain.categories.models import CategoryPackageFootprint, PartCategory
from app.domain.categories.tree import ancestor_ids, load_parent_map
from app.domain.eda import kicad_refs, package_code
from app.domain.eda.models import EdaFootprint, EdaSymbol

__all__ = [
    "PackageEntry",
    "assert_default_symbol",
    "normalized_package",
    "package_entries",
    "set_package_footprint",
    "remove_package_footprint",
    "active_category",
]

# Characters that mean the caller sent a LIST of packages (DigiKey's
# `DO-214AC, SMA`) or something a path segment cannot carry. A map key is
# one package.
_FORBIDDEN_IN_KEY = (",", ";", "/", "\\")


@dataclass(frozen=True)
class PackageEntry:
    """One row of a category's effective package map."""

    package: str
    footprint: EdaFootprint
    footprint_ref: str
    category_id: UUID
    inherited: bool

    def as_dict(self) -> dict[str, Any]:
        return {
            "package": self.package,
            "footprint_id": str(self.footprint.id),
            "footprint_name": self.footprint.name,
            "footprint_ref": self.footprint_ref,
            "footprint_archived": self.footprint.archived_at is not None,
            "footprint_source": self.footprint.source,
            "category_id": str(self.category_id),
            "inherited": self.inherited,
        }


def assert_default_symbol(
    db: Session, *, ws: Any, symbol_id: UUID | None, changed: bool
) -> EdaSymbol | None:
    """Validate a category's `default_symbol_id` against the workspace.

    404 `eda_symbol.not_found` for a missing or foreign id (never 403 —
    ADR-0002). An ARCHIVED symbol is a 409 `eda.archived` only when the
    value changes, the rule `eda/service.py::assert_category` uses, so a
    settings form that round-trips an unchanged (since-archived) value
    still saves.
    """
    if symbol_id is None:
        return None
    from app.domain.eda import service as eda_service

    symbol = eda_service.get_entry(db, ws=ws, Model=EdaSymbol, entry_id=symbol_id)
    if changed and symbol.archived_at is not None:
        raise_http(
            status.HTTP_409_CONFLICT,
            code=ErrorCodes.EDA_ARCHIVED,
            message=f'symbol "{symbol.name}" is archived',
            existing_id=str(symbol.id),
        )
    return symbol


def active_category(db: Session, *, ws: Any, category_id: UUID) -> PartCategory:
    """The category for a WRITE: 404 if missing/foreign, 409 if archived."""
    from app.domain.categories.service import get_category

    category = get_category(db, ws=ws, category_id=category_id)
    if category.archived_at is not None:
        raise_http(
            status.HTTP_409_CONFLICT,
            code=ErrorCodes.CATEGORY_ARCHIVED,
            message=f'category "{category.name}" is archived',
            existing_id=str(category.id),
        )
    return category


def normalized_package(raw: str) -> str:
    """The stored form of a map key, or a 422 `category.package_invalid`."""
    if any(ch in raw for ch in _FORBIDDEN_IN_KEY):
        raise_http(
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            code=ErrorCodes.CATEGORY_PACKAGE_INVALID,
            message="a package key is one package code, e.g. 0402 or SOD-123F",
            package=raw[:100],
        )
    code = package_code.normalize(raw)
    # A parenthesis is fine only as a chip size's metric twin (`0402 (1005
    # Metric)` -> `0402`). `SMA (DO-214AC)` would be stored verbatim, and
    # `candidates` always splits it in two, so no part could ever match it.
    if code is not None and ("(" in raw or ")" in raw):
        if package_code.candidates(raw) != (code,):
            code = None
    if code is None:
        raise_http(
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            code=ErrorCodes.CATEGORY_PACKAGE_INVALID,
            message=(
                "package must be a package code of at most "
                f"{package_code.MAX_LENGTH} characters"
            ),
            package=raw[:100],
        )
    return code


def _rows(
    db: Session, *, ws_id: UUID, category_ids: list[UUID]
) -> list[tuple[CategoryPackageFootprint, EdaFootprint, str | None]]:
    """Map rows of these categories with their footprint (archived
    included — the settings page must show a dangling entry) and the
    footprint's own active category slug, for its KiCad ref."""
    if not category_ids:
        return []
    own_category = aliased(PartCategory, name="mapped_category")
    return [
        (row[0], row[1], row[2])
        for row in db.execute(
            select(CategoryPackageFootprint, EdaFootprint, own_category.library_slug)
            .join(
                EdaFootprint,
                and_(
                    EdaFootprint.id == CategoryPackageFootprint.footprint_id,
                    EdaFootprint.workspace_id == ws_id,
                ),
            )
            .outerjoin(
                own_category,
                and_(
                    own_category.id == EdaFootprint.category_id,
                    own_category.workspace_id == ws_id,
                    own_category.archived_at.is_(None),
                ),
            )
            .where(CategoryPackageFootprint.workspace_id == ws_id)
            .where(CategoryPackageFootprint.category_id.in_(category_ids))
            .order_by(CategoryPackageFootprint.package)
        ).all()
    ]


def package_entries(db: Session, *, ws: Any, category: PartCategory) -> list[PackageEntry]:
    """The category's own map entries, then the inherited ones.

    An inherited entry is listed only for a code no nearer category maps
    to an ACTIVE footprint — the entry a part here would get. Ancestors are walked through the
    ACTIVE tree; an archived ancestor ends the walk, as in the resolver.
    """
    parent_map = load_parent_map(db, workspace_id=ws.id)
    active = set(
        db.execute(
            select(PartCategory.id)
            .where(PartCategory.workspace_id == ws.id)
            .where(PartCategory.archived_at.is_(None))
        ).scalars()
    )
    chain = [category.id]
    for ancestor in ancestor_ids(parent_map, category.id):
        if ancestor not in active:
            break
        chain.append(ancestor)

    by_category: dict[UUID, list[tuple[CategoryPackageFootprint, EdaFootprint, str | None]]]
    by_category = {}
    for row in _rows(db, ws_id=ws.id, category_ids=chain):
        by_category.setdefault(row[0].category_id, []).append(row)

    out: list[PackageEntry] = []
    seen: set[str] = set()
    for depth, category_id in enumerate(chain):
        for mapping, footprint, slug in by_category.get(category_id, []):
            key = mapping.package.upper()
            if key in seen:
                continue
            # An entry whose footprint is archived is listed (so it can be
            # fixed) but does not shadow an ancestor's: the resolver skips
            # it and serves the ancestor's, and the list must say so.
            if footprint.archived_at is None:
                seen.add(key)
            out.append(
                PackageEntry(
                    package=mapping.package,
                    footprint=footprint,
                    footprint_ref=kicad_refs.footprint_ref(footprint, slug),
                    category_id=category_id,
                    inherited=depth > 0,
                )
            )
    return out


def _own_row(
    db: Session, *, ws_id: UUID, category_id: UUID, package: str
) -> CategoryPackageFootprint | None:
    return db.execute(
        select(CategoryPackageFootprint)
        .where(CategoryPackageFootprint.workspace_id == ws_id)
        .where(CategoryPackageFootprint.category_id == category_id)
        .where(CategoryPackageFootprint.package == package)
    ).scalar_one_or_none()


def set_package_footprint(
    db: Session,
    *,
    ws: Any,
    category: PartCategory,
    package: str,
    footprint_id: UUID,
    user_id: UUID | None,
) -> tuple[CategoryPackageFootprint, EdaFootprint, str]:
    """Point `package` at `footprint_id` on this category.

    Returns `(row, footprint, outcome)` with outcome `created`, `updated`
    or `unchanged` — the route answers 201 / 200 / 200 and writes an audit
    row for the first two only. `package` must already be normalised.
    """
    from app.domain.eda import service as eda_service

    footprint = eda_service.get_entry(db, ws=ws, Model=EdaFootprint, entry_id=footprint_id)
    if footprint.archived_at is not None:
        raise_http(
            status.HTTP_409_CONFLICT,
            code=ErrorCodes.EDA_ARCHIVED,
            message=f'footprint "{footprint.name}" is archived',
            existing_id=str(footprint.id),
        )

    existing = _own_row(db, ws_id=ws.id, category_id=category.id, package=package)
    if existing is not None:
        if existing.footprint_id == footprint.id:
            return existing, footprint, "unchanged"
        existing.footprint_id = footprint.id
        existing.updated_at = utcnow()
        db.flush()
        return existing, footprint, "updated"

    row = CategoryPackageFootprint(
        workspace_id=ws.id,
        category_id=category.id,
        package=package,
        footprint_id=footprint.id,
        created_by=user_id,
    )
    try:
        with db.begin_nested():
            db.add(row)
            db.flush()
    except IntegrityError:
        # A concurrent PUT of the same key won the insert; apply ours on
        # top of it, which is what a second PUT would have done anyway.
        raced = _own_row(db, ws_id=ws.id, category_id=category.id, package=package)
        if raced is None:
            raise
        raced.footprint_id = footprint.id
        raced.updated_at = utcnow()
        db.flush()
        return raced, footprint, "updated"
    return row, footprint, "created"


def remove_package_footprint(
    db: Session, *, ws: Any, category: PartCategory, package: str
) -> CategoryPackageFootprint:
    """Delete this category's own entry for `package`; 404
    `category.package_footprint_not_found` when it has none (an INHERITED
    entry is removed on the category that defines it)."""
    row = _own_row(db, ws_id=ws.id, category_id=category.id, package=package)
    if row is None:
        raise_http(
            status.HTTP_404_NOT_FOUND,
            code=ErrorCodes.CATEGORY_PACKAGE_FOOTPRINT_NOT_FOUND,
            message=f'category "{category.name}" has no own footprint for package {package}',
            package=package,
        )
    db.delete(row)
    db.flush()
    return row
