"""Parametric-category CAD enforcement — who may attach a symbol or footprint.

A part filed under a PARAMETRIC category gets its KiCad symbol and
footprint from the category tree (ADR-0037, `cad_defaults.py`): every
capacitor draws the one hosted `C`, and its footprint is whatever the
category's package map holds for its `package` spec. A vendor archive
for a 100 nF 0402 capacitor still ships a symbol called
`GRM155R71C104KA88D` and a footprint called `CAPC1005X55N`; attaching
them per part is exactly how the library grew 37 `C_*` symbols. So the
write paths that attach CAD files to a part ask this module first.

**Parametric** means the part's category chain resolves a HOSTED default
symbol (`cad_defaults.SOURCE_CATEGORY`), or carries a package map at
some level. A category with only a text `default_symbol_ref` is not:
nothing hosted is being protected.

Which slots the category GOVERNS:

* ``symbol`` — when the chain resolves a hosted default symbol;
* ``footprint`` — when the part's `package` maps
  (`cad_defaults.SOURCE_PACKAGE_MAP`). An unmapped package — a
  vendor-specific power inductor, say — still takes a per-part footprint.

What the write paths do with a governed slot:

* **Imports** (vendor zip, LCSC, a single upload with `part_id`) store
  the files as library entries — provenance — and leave the slot
  empty, reporting it as `inherited`. Passing `override_reason` attaches
  them anyway, and the override is audited.
* **`PUT /api/parts/{id}/eda` / `set_part_eda`** refuse (422
  `eda.override_reason_required`) a payload that puts something NEW into
  a governed slot without `override_reason`. Sending back the value the
  slot already holds is not a new override — the CAD tab and an agent
  following "read, then pass back what you keep" both round-trip it.

A non-parametric part is untouched by all of it.

Workspace isolation: every query here (through `cad_defaults` and
`kicad_specs`) filters by the caller's workspace id.
"""
from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from fastapi import status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.errors import ErrorCodes, raise_http
from app.domain.categories.models import PartCategory
from app.domain.eda import cad_defaults, kicad_specs, package_code
from app.domain.eda.cad_defaults import (
    NOTHING,
    SOURCE_CATEGORY,
    SOURCE_PACKAGE_MAP,
    Resolved,
)

__all__ = [
    "AUDIT_ACTION",
    "OVERRIDE_REASON_MAX",
    "SLOT_FOOTPRINT",
    "SLOT_SYMBOL",
    "CategorySupply",
    "ImportDecision",
    "attached_overrides",
    "audit_comment",
    "category_supply",
    "check_config_override",
    "clean_reason",
    "decide_import",
    "part_supply",
    "resolution",
    "wire_import",
]

SLOT_SYMBOL = "symbol"
SLOT_FOOTPRINT = "footprint"
_SLOTS = (SLOT_SYMBOL, SLOT_FOOTPRINT)

# The audit action an override writes, beside the ordinary
# `part_eda.updated` / `part_eda.imported` row of the same request.
AUDIT_ACTION = "part_eda.cad_override"

# `override_reason` is free text an auditor reads; long enough for a
# sentence ("vendor footprint has the thermal pad the canonical one
# lacks"), short enough that it is not a document.
OVERRIDE_REASON_MAX = 500

# The canonical spec key a part's package lives under — the same key
# `kicad_library.py` hands the package map.
PACKAGE_KEY = "package"


@dataclass(frozen=True)
class CategorySupply:
    """What a part's category tree supplies for its two KiCad slots."""

    symbol: Resolved
    footprint: Resolved
    has_package_map: bool

    @property
    def parametric(self) -> bool:
        return self.symbol.source == SOURCE_CATEGORY or self.has_package_map

    def governs(self, slot: str) -> bool:
        if slot == SLOT_SYMBOL:
            return self.symbol.source == SOURCE_CATEGORY
        return self.footprint.source == SOURCE_PACKAGE_MAP

    @property
    def governed(self) -> frozenset[str]:
        return frozenset(slot for slot in _SLOTS if self.governs(slot))

    def resolved(self, slot: str) -> Resolved:
        return self.symbol if slot == SLOT_SYMBOL else self.footprint


NOT_PARAMETRIC = CategorySupply(symbol=NOTHING, footprint=NOTHING, has_package_map=False)


def category_supply(
    db: Session, *, ws_id: UUID, category_id: UUID | None, package: str | None
) -> CategorySupply:
    """The supply for a part filed under `category_id` with this `package`.

    An absent, foreign or archived category supplies nothing — the same
    rule the KiCad library follows.
    """
    if category_id is None:
        return NOT_PARAMETRIC
    category = db.execute(
        select(PartCategory)
        .where(PartCategory.id == category_id)
        .where(PartCategory.workspace_id == ws_id)
        .where(PartCategory.archived_at.is_(None))
    ).scalar_one_or_none()
    if category is None:
        return NOT_PARAMETRIC
    defaults = cad_defaults.load(
        db,
        workspace_id=ws_id,
        categories=[category],
        need_symbols=True,
        need_packages=True,
    )
    # `load` fetches package maps for the category's chain only, so any
    # entry at all means some level of the chain maps packages.
    return CategorySupply(
        symbol=defaults.symbol(category.id),
        footprint=defaults.footprint(category.id, package_code.candidates(package)),
        has_package_map=any(defaults.packages.values()),
    )


def part_supply(db: Session, *, ws_id: UUID, part: Any) -> CategorySupply:
    """`category_supply` for a stored part, its `package` spec read here."""
    if part.category_id is None:
        return NOT_PARAMETRIC
    specs = kicad_specs.custom_fields_by_part(
        db, workspace_id=ws_id, part_ids=[part.id], keys={PACKAGE_KEY}
    )
    package = specs.get(part.id, {}).get(PACKAGE_KEY)
    return category_supply(db, ws_id=ws_id, category_id=part.category_id, package=package)


def clean_reason(reason: str | None) -> str | None:
    """A usable override reason, or None for absent / blank."""
    text = (reason or "").strip()
    return text[:OVERRIDE_REASON_MAX] or None


# --------------------------------------------------------------------------
# Imports
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class ImportDecision:
    """Which of an import's slots are withheld, and which are overrides."""

    supply: CategorySupply
    withheld: frozenset[str]
    overridden: frozenset[str]
    reason: str | None

    def payload(self) -> dict[str, Any]:
        """The response half every import door adds: `inherited` (slots
        the vendor file was NOT attached to) and `overridden`."""
        return {
            "inherited": sorted(self.withheld),
            "overridden": sorted(self.overridden),
        }


def decide_import(
    db: Session,
    *,
    ws_id: UUID,
    part: Any,
    offered: Iterable[str],
    override_reason: str | None,
) -> ImportDecision:
    """Decide what an import may attach to `part`.

    `offered` is the slots the import actually carries files for. A
    governed slot is withheld, unless `override_reason` is given, in which
    case it is attached and recorded as an override.
    """
    supply = part_supply(db, ws_id=ws_id, part=part)
    governed = supply.governed & frozenset(offered)
    reason = clean_reason(override_reason)
    if reason is not None:
        return ImportDecision(supply, frozenset(), governed, reason)
    return ImportDecision(supply, governed, frozenset(), None)


def attached_overrides(config: Any, decision: ImportDecision, result: Any) -> list[str]:
    """The overridden slots the import really filled — an occupied slot
    without `overwrite` is left alone, and that is no override."""
    if config is None or not decision.overridden:
        return []
    rows = {
        SLOT_SYMBOL: result.symbols[0] if result.symbols else None,
        SLOT_FOOTPRINT: result.footprints[0] if result.footprints else None,
    }
    return sorted(
        slot
        for slot in decision.overridden
        if rows[slot] is not None and getattr(config, f"{slot}_id") == rows[slot].id
    )


def audit_comment(slots: Iterable[str], reason: str) -> str:
    """`slots=…;reason=…` — the reason is the user's own sentence, kept
    because an override without its why is the thing this records."""
    return f"slots={','.join(sorted(slots))};reason={reason}"


# --------------------------------------------------------------------------
# PUT /api/parts/{id}/eda and set_part_eda
# --------------------------------------------------------------------------


def check_config_override(
    db: Session, *, ws_id: UUID, part: Any, payload: Any, current: Any
) -> tuple[list[str], str | None]:
    """The governed slots `payload` newly overrides, and the reason.

    Raises 422 `eda.override_reason_required` when there is at least one
    and no reason. `current` is the stored `PartEda` (or None).
    """
    supply = part_supply(db, ws_id=ws_id, part=part)
    if not supply.governed:
        return [], None
    changed: list[str] = []
    for slot in sorted(supply.governed):
        wanted = (getattr(payload, f"{slot}_id"), getattr(payload, f"{slot}_ref_external"))
        if wanted == (None, None):
            continue
        held = (
            (getattr(current, f"{slot}_id"), getattr(current, f"{slot}_ref_external"))
            if current is not None
            else (None, None)
        )
        if wanted != held:
            changed.append(slot)
    reason = clean_reason(getattr(payload, "override_reason", None))
    if changed and reason is None:
        inherited = {
            slot: {
                "source": supply.resolved(slot).source,
                "ref": supply.resolved(slot).ref,
            }
            for slot in changed
        }
        raise_http(
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            ErrorCodes.EDA_OVERRIDE_REASON_REQUIRED,
            (
                f"this part's category supplies its {' and '.join(changed)}; "
                "leave the slot empty to inherit it, or pass override_reason "
                "to attach a per-part one"
            ),
            slots=changed,
            inherited=inherited,
        )
    return changed, reason


# --------------------------------------------------------------------------
# The import doors' shared half
# --------------------------------------------------------------------------


def wire_import(
    db: Session,
    *,
    ws: Any,
    part: Any,
    user_id: UUID | None,
    result: Any,
    overwrite: bool,
    override_reason: str | None,
) -> tuple[ImportDecision, bool, list[str]]:
    """`importer.wire_part` behind the parametric check.

    Returns the decision, whether the part's config changed, and the
    governed slots actually attached under an override (for the caller's
    `part_eda.cad_override` audit row — each door audits its own way).
    """
    from app.domain.eda import importer
    from app.domain.eda import service as eda_service

    offered = [
        slot
        for slot, rows in ((SLOT_SYMBOL, result.symbols), (SLOT_FOOTPRINT, result.footprints))
        if rows
    ]
    decision = decide_import(
        db, ws_id=ws.id, part=part, offered=offered, override_reason=override_reason
    )
    changed = importer.wire_part(
        db,
        ws=ws,
        part=part,
        user_id=user_id,
        result=result,
        overwrite=overwrite,
        skip=decision.withheld,
    )
    overrides: list[str] = []
    if changed and decision.overridden:
        config = eda_service.get_part_eda(db, ws=ws, part=part)
        overrides = attached_overrides(config, decision, result)
    return decision, changed, overrides


def resolution(db: Session, *, ws_id: UUID, part: Any) -> dict[str, Any]:
    """Where the part's two slots resolve from now — `get_part_eda`'s
    `*_source` / `*_ref_resolved` keys."""
    from app.domain.eda import kicad_library

    refs = kicad_library.part_references(db, workspace_id=ws_id, part_ids=[part.id]).get(
        part.id
    )
    return cad_defaults.resolution_payload(refs)
