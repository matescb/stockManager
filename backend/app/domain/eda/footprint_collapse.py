"""The `footprint-collapse` job: let the category package map take over.

Parametric CAD (ADR-0037, plan Phase 3 item 9). A category maps a
package code to ONE hosted canonical footprint (`category_package_footprints`,
inherited down the tree), and `kicad_library._resolve_footprint` reads
that map only when the part names no footprint of its own. Every vendor
zip the importer unpacked, and every `Resistor_SMD:…` ref somebody typed,
therefore hides the map. This job clears the part's own footprint —
`part_eda.footprint_id` or `footprint_ref_external` — so the map answers.

It is a land-pattern change, so it is never blind. For each candidate
the report carries the old footprint, the new one, and a pad-geometry
diff (`pad_geometry.diff`: pad counts, the worst pad-size delta and the
worst pad-position delta in mm). A part is FLAGGED, and not changed, when

* the pad count or the pad numbers differ;
* either delta exceeds the tolerance (`--tolerance-mm`, default 0.15);
* the geometry cannot be read — an unreadable file, or an external stock
  ref, whose file lives in the user's local KiCad and never here. An
  external ref is compared by NAME only (`Resistor_SMD:R_0402_1005Metric`
  against a canonical `R_0402_1005Metric`); with `--trust-stock-names`
  a matching name is cleared, a differing one is still flagged;
* the part is a polarised two-terminal part (a polarised category —
  diode, LED, electrolytic, tantalum — or a polarised symbol) and its
  own symbol does not put the cathode / + on pin 1. The copper of the
  two footprints is the same either way round, but the canonical one
  marks pad 1 as cathode / +; a vendor pair drawn with K on pin 2 would
  be assembled reversed. A part with no symbol of its own uses the
  category default (canonical, pin 1 = K / +), and an external
  `Device:` symbol is KiCad's own (the same convention): both pass.

The report also lists what goes stale on the old footprint: the fitted
3D placements on its model links (`eda_footprint_models.placement`) and
the part's pin/pad acceptances recorded against its file hash. Neither is
touched — the placement belongs to the footprint row, which other parts
may still use, and a stale acceptance is already reported as such by the
pin/pad check.

**What it will not touch**

* A part whose package does not resolve through a package map (no
  `package` spec, no map entry, no category). There is nothing to take
  over, and clearing would hand the part a text default or nothing.
* An archived own footprint — `_resolve_footprint` already skips it, so
  the map is already answering.
* Archived parts, and the footprint rows themselves.
* A config changed since the candidates were read (`skipped`).

Dry run by default; `--apply` needs `--report`, because the CSV is the
only record of which footprint (or which typed ref) each part had.
"""
from __future__ import annotations

import csv
import logging
import sys
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace
from typing import TextIO
from uuid import UUID

from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session, aliased

from app.core.csv_safety import safe_row
from app.domain.audit.service import log as audit_log
from app.domain.categories.models import PartCategory
from app.domain.categories.service import category_name_paths
from app.domain.eda import cad_defaults, kicad_refs, package_code, pad_geometry
from app.domain.eda import symbol_collapse_rules as scr
from app.domain.eda.footprint_collapse_stale import stale_acceptances, stale_placements
from app.domain.eda.geometry_dedupe import TWO_TERMINAL, polar_name, polar_path
from app.domain.eda.kicad_specs import custom_fields_by_part
from app.domain.eda.model_placement import read_footprint
from app.domain.eda.models import EdaFootprint, EdaSymbol, PartEda
from app.domain.parts.models import Part
from app.domain.workspaces.models import Workspace

logger = logging.getLogger(__name__)

__all__ = [
    "AUDIT_ACTION",
    "CLEARED",
    "CSV_COLUMNS",
    "FLAGGED",
    "SKIPPED",
    "WOULD_CLEAR",
    "Candidate",
    "collapse_candidates",
    "run_footprint_collapse",
    "write_report",
]

AUDIT_ACTION = "eda.footprint_collapse"

CSV_COLUMNS = (
    "workspace_id",
    "workspace_name",
    "part_id",
    "part_name",
    "category",
    "package",
    "old_footprint",
    "old_kind",
    "old_footprint_id",
    "new_footprint",
    "geometry",
    "pads_old",
    "pads_new",
    "max_pad_size_delta_mm",
    "max_pad_position_delta_mm",
    "stale_model_placements",
    "stale_pin_pad_acceptances",
    "action",
    "detail",
)

WOULD_CLEAR = "would_clear"
CLEARED = "cleared"
FLAGGED = "flagged"
SKIPPED = "skipped"

KIND_HOSTED = "hosted"
KIND_EXTERNAL = "external"
GEOMETRY_COMPARED = "compared"
GEOMETRY_UNKNOWN = "unknown"

REASON_CHANGED = "the part's EDA config changed during the run; re-run the job"
REASON_POLARITY = (
    "polarised two-pad part: its own symbol does not put the cathode/+ on pin 1 "
    "(or cannot be read), and the canonical footprint marks pad 1"
)
_KICAD_DEVICE_LIB = "Device:"
_PACKAGE_KEY = "package"


@dataclass(frozen=True)
class Candidate:
    """One part whose own footprint the package map would replace."""

    workspace_id: UUID
    workspace_name: str
    part_id: UUID
    part_name: str
    category_name: str
    package: str
    old_footprint: str
    old_kind: str
    old_footprint_id: UUID | None
    old_ref_external: str | None
    new_footprint: str
    geometry: str = GEOMETRY_UNKNOWN
    pads_old: int | None = None
    pads_new: int | None = None
    max_size_delta: float | None = None
    max_position_delta: float | None = None
    stale_placements: str = ""
    stale_acceptances: int = 0
    action: str = WOULD_CLEAR
    detail: str = ""

    def as_row(self) -> dict[str, str]:
        def text(value: object) -> str:
            return "" if value is None else str(value)

        return {
            "workspace_id": str(self.workspace_id),
            "workspace_name": self.workspace_name,
            "part_id": str(self.part_id),
            "part_name": self.part_name,
            "category": self.category_name,
            "package": self.package,
            "old_footprint": self.old_footprint,
            "old_kind": self.old_kind,
            # The rollback key for a hosted footprint: `old_footprint` is
            # a library ref, this is the row to put back in footprint_id.
            "old_footprint_id": text(self.old_footprint_id),
            "new_footprint": self.new_footprint,
            "geometry": self.geometry,
            "pads_old": text(self.pads_old),
            "pads_new": text(self.pads_new),
            "max_pad_size_delta_mm": text(self.max_size_delta),
            "max_pad_position_delta_mm": text(self.max_position_delta),
            "stale_model_placements": self.stale_placements,
            "stale_pin_pad_acceptances": str(self.stale_acceptances),
            "action": self.action,
            "detail": self.detail,
        }


@dataclass(frozen=True)
class _Row:
    part: Part
    config: PartEda
    footprint: EdaFootprint | None
    footprint_slug: str | None
    category: PartCategory


def assert_workspace_exists(db: Session, workspace_id: UUID | None) -> None:
    """A `--workspace` naming nothing is a usage error, not an empty report."""
    if workspace_id is not None and db.get(Workspace, workspace_id) is None:
        raise LookupError(f"no workspace with id {workspace_id}")


def _rows(db: Session, workspace_id: UUID) -> list[_Row]:
    """Active categorised parts that name a footprint KiCad would use.

    Every join is workspace-constrained. An archived own footprint does
    not join, and the WHERE then drops the part unless it has an external
    ref — the map already answers for it.
    """
    category = aliased(PartCategory, name="part_category")
    own_category = aliased(PartCategory, name="footprint_category")
    stmt = (
        select(Part, PartEda, EdaFootprint, own_category.library_slug, category)
        .join(PartEda, and_(PartEda.part_id == Part.id, PartEda.workspace_id == Part.workspace_id))
        .join(
            category,
            and_(
                category.id == Part.category_id,
                category.workspace_id == Part.workspace_id,
                category.archived_at.is_(None),
            ),
        )
        .outerjoin(
            EdaFootprint,
            and_(
                EdaFootprint.id == PartEda.footprint_id,
                EdaFootprint.workspace_id == Part.workspace_id,
                EdaFootprint.archived_at.is_(None),
            ),
        )
        .outerjoin(
            own_category,
            and_(
                own_category.id == EdaFootprint.category_id,
                own_category.workspace_id == Part.workspace_id,
                own_category.archived_at.is_(None),
            ),
        )
        .where(Part.workspace_id == workspace_id)
        .where(Part.archived_at.is_(None))
        .where(
            or_(
                EdaFootprint.id.is_not(None),
                func.coalesce(PartEda.footprint_ref_external, "") != "",
            )
        )
        .order_by(Part.name.asc(), Part.id.asc())
    )
    return [_Row(*row) for row in db.execute(stmt)]


class _Pads:
    """Pads per footprint row, parsed once per run."""

    def __init__(self, workspace_id: UUID) -> None:
        self.workspace_id = workspace_id
        self.cache: dict[str, tuple[pad_geometry.Pad, ...] | None] = {}

    def of(self, footprint: EdaFootprint) -> tuple[pad_geometry.Pad, ...] | None:
        if footprint.sha256 not in self.cache:
            node = read_footprint(self.workspace_id, footprint)
            try:
                found = pad_geometry.pads(node) if node is not None else ()
            except pad_geometry.PadGeometryError:
                # A pad nothing can measure (non-finite number): this one
                # footprint reads as unreadable and is FLAGGED; the run,
                # which walks every workspace, goes on.
                found = ()
            self.cache[footprint.sha256] = found or None
        return self.cache[footprint.sha256]


def _entry(ref: str) -> str:
    return ref.split(":", 1)[1] if ":" in ref else ref


def _judge(
    base: Candidate,
    row: _Row,
    new: EdaFootprint,
    pads: _Pads,
    *,
    tolerance: float,
    trust_stock_names: bool,
) -> Candidate:
    """Stamp the geometry and the verdict onto one candidate."""
    if row.config.footprint_ref_external:
        name_matches = _entry(row.config.footprint_ref_external).casefold() == new.name.casefold()
        if not name_matches:
            return replace(
                base,
                action=FLAGGED,
                detail=f"geometry unknown: stock entry name differs from {new.name}",
            )
        if trust_stock_names:
            return replace(base, detail="geometry unknown: stock name matches (trusted)")
        return replace(
            base,
            action=FLAGGED,
            detail="geometry unknown: stock name matches; pass --trust-stock-names to clear",
        )

    assert row.footprint is not None
    old_pads, new_pads = pads.of(row.footprint), pads.of(new)
    if old_pads is None or new_pads is None:
        which = "old" if old_pads is None else "new"
        return replace(
            base, action=FLAGGED, detail=f"geometry unknown: {which} footprint unreadable"
        )
    result = pad_geometry.diff(old_pads, new_pads)
    judged = replace(
        base,
        geometry=GEOMETRY_COMPARED,
        pads_old=result.count_old,
        pads_new=result.count_new,
        max_size_delta=result.max_size_delta,
        max_position_delta=result.max_position_delta,
    )
    if not result.numbers_match:
        return replace(judged, action=FLAGGED, detail="pad count or pad numbers differ")
    if not result.within(tolerance):
        return replace(judged, action=FLAGGED, detail=f"pad delta exceeds {tolerance} mm")
    if row.footprint.id == new.id:
        return replace(judged, detail="already the package-mapped footprint")
    return judged


def _own_symbols(db: Session, ws_id: UUID, rows: list[_Row]) -> dict[UUID, EdaSymbol]:
    ids = {row.config.symbol_id for row in rows if row.config.symbol_id}
    if not ids:
        return {}
    return {
        s.id: s
        for s in db.execute(
            select(EdaSymbol).where(EdaSymbol.workspace_id == ws_id).where(EdaSymbol.id.in_(ids))
        ).scalars()
    }


def _polarity_ok(ws_id: UUID, row: _Row, path: str | None, symbol: EdaSymbol | None) -> bool:
    """A two-pad part keeps the canonical (pad-1-marked) footprint only
    when its symbol puts the cathode / + on pin 1, or nothing says it is
    polarised."""
    external = row.config.symbol_ref_external or ""
    pins = scr.read_pins(ws_id, symbol.sha256) if symbol is not None else None
    polarised = (
        polar_path(path)
        or polar_name(external)
        or (symbol is not None and polar_name(symbol.name))
        or (symbol is not None and pins is not None and scr.is_polarised(symbol.name, pins))
    )
    if not polarised:
        return True
    if symbol is None:
        return not external or external.startswith(_KICAD_DEVICE_LIB)
    return pins is not None and scr.pin_one_is_canonical(pins)


def _workspace_candidates(
    db: Session, ws: Workspace, *, tolerance: float, trust_stock_names: bool
) -> list[Candidate]:
    rows = _rows(db, ws.id)
    if not rows:
        return []
    paths = category_name_paths(db, ws_id=ws.id, category_ids=[r.category.id for r in rows])
    symbols = _own_symbols(db, ws.id, rows)
    defaults = cad_defaults.load(
        db,
        workspace_id=ws.id,
        categories=[row.category for row in rows],
        need_symbols=False,
        need_packages=True,
    )
    packages = custom_fields_by_part(
        db, workspace_id=ws.id, part_ids=[row.part.id for row in rows], keys={_PACKAGE_KEY}
    )
    pads = _Pads(ws.id)
    out: list[tuple[_Row, EdaFootprint, Candidate]] = []
    for row in rows:
        package = packages.get(row.part.id, {}).get(_PACKAGE_KEY)
        resolved = defaults.footprint(row.category.id, package_code.candidates(package))
        if resolved.source != cad_defaults.SOURCE_PACKAGE_MAP or resolved.hosted is None:
            continue
        external = row.config.footprint_ref_external or None
        base = Candidate(
            workspace_id=ws.id,
            workspace_name=ws.name,
            part_id=row.part.id,
            part_name=row.part.name,
            category_name=row.category.name,
            package=package or "",
            old_footprint=external
            or kicad_refs.footprint_ref(row.footprint, row.footprint_slug),
            old_kind=KIND_EXTERNAL if external else KIND_HOSTED,
            old_footprint_id=None if external else row.footprint.id,
            old_ref_external=external,
            new_footprint=resolved.ref or "",
        )
        judged = _judge(
            base, row, resolved.hosted, pads,
            tolerance=tolerance, trust_stock_names=trust_stock_names,
        )
        if (
            judged.action == WOULD_CLEAR
            and judged.old_kind == KIND_HOSTED
            and judged.pads_old == TWO_TERMINAL
            and row.footprint is not None
            and row.footprint.id != resolved.hosted.id
            and not _polarity_ok(
                ws.id, row, paths.get(row.category.id), symbols.get(row.config.symbol_id)
            )
        ):
            judged = replace(judged, action=FLAGGED, detail=REASON_POLARITY)
        out.append((row, resolved.hosted, judged))
    return _with_stale(db, ws.id, out)


def _with_stale(
    db: Session, workspace_id: UUID, items: list[tuple[_Row, EdaFootprint, Candidate]]
) -> list[Candidate]:
    """List what goes stale on the old footprint, for hosted ones that change."""
    changing = [
        (row, new, c) for row, new, c in items
        if row.footprint is not None and not row.config.footprint_ref_external
        and row.footprint.id != new.id
    ]
    placements = stale_placements(
        db, workspace_id=workspace_id, footprint_ids={row.footprint.id for row, _, _ in changing}
    )
    acceptances = stale_acceptances(
        db,
        workspace_id=workspace_id,
        pairs={(row.part.id, row.footprint.sha256) for row, new, _ in changing
               if row.footprint.sha256 != new.sha256},
    )
    out = []
    for row, _new, candidate in items:
        if row.footprint is None or candidate.old_kind != KIND_HOSTED:
            out.append(candidate)
            continue
        out.append(
            replace(
                candidate,
                stale_placements=";".join(placements.get(row.footprint.id, ())),
                stale_acceptances=acceptances.get((row.part.id, row.footprint.sha256), 0),
            )
        )
    return out


def collapse_candidates(
    db: Session,
    *,
    workspace_id: UUID | None = None,
    tolerance: float = pad_geometry.DEFAULT_TOLERANCE_MM,
    trust_stock_names: bool = False,
) -> list[Candidate]:
    """Every part the package map would take over, flagged or not."""
    assert_workspace_exists(db, workspace_id)
    stmt = select(Workspace).order_by(Workspace.name.asc(), Workspace.id.asc())
    if workspace_id is not None:
        stmt = stmt.where(Workspace.id == workspace_id)
    out: list[Candidate] = []
    for ws in db.execute(stmt).scalars():
        out += _workspace_candidates(
            db, ws, tolerance=tolerance, trust_stock_names=trust_stock_names
        )
    return out


def _apply_workspace(db: Session, ws_id: UUID, rows: Sequence[Candidate]) -> list[Candidate]:
    """Clear the clearable rows of one workspace; re-check each config first."""
    wanted = [row for row in rows if row.action == WOULD_CLEAR]
    configs = {
        config.part_id: config
        for config in db.execute(
            select(PartEda)
            .where(PartEda.workspace_id == ws_id)
            .where(PartEda.part_id.in_([row.part_id for row in wanted]))
        ).scalars()
    } if wanted else {}
    outcomes: list[Candidate] = []
    cleared: list[Candidate] = []
    for row in rows:
        if row.action != WOULD_CLEAR:
            outcomes.append(row)
            continue
        config = configs.get(row.part_id)
        if config is None or (config.footprint_id, config.footprint_ref_external or None) != (
            row.old_footprint_id,
            row.old_ref_external,
        ):
            outcomes.append(replace(row, action=SKIPPED, detail=REASON_CHANGED))
            continue
        config.footprint_id = None
        config.footprint_ref_external = None
        stamped = replace(row, action=CLEARED)
        outcomes.append(stamped)
        cleared.append(stamped)
    if cleared:
        db.flush()
        audit_log(
            db,
            ws=db.get(Workspace, ws_id),
            user=None,
            action=AUDIT_ACTION,
            target_type="part",
            target_ids=[row.part_id for row in cleared],
            comment=f"collapsed={len(cleared)} onto package-mapped footprints",
        )
    return outcomes


def _apply(db: Session, candidates: Sequence[Candidate]) -> list[Candidate]:
    by_workspace: dict[UUID, list[Candidate]] = {}
    for candidate in candidates:
        by_workspace.setdefault(candidate.workspace_id, []).append(candidate)
    outcomes: list[Candidate] = []
    for ws_id, rows in by_workspace.items():
        outcomes += _apply_workspace(db, ws_id, rows)
    return outcomes


def write_report(candidates: Iterable[Candidate], stream: TextIO) -> None:
    writer = csv.DictWriter(stream, fieldnames=list(CSV_COLUMNS), lineterminator="\n")
    writer.writeheader()
    for candidate in candidates:
        writer.writerow(safe_row(candidate.as_row()))


def run_footprint_collapse(
    db: Session,
    *,
    apply: bool = False,
    workspace_id: UUID | None = None,
    tolerance: float | None = None,
    trust_stock_names: bool = False,
    stream: TextIO | None = None,
) -> int:
    """`run_job` entry point: the number of parts cleared (or, dry, that
    would be). Flagged and skipped rows are reported, not counted."""
    outcomes = collapse_candidates(
        db,
        workspace_id=workspace_id,
        tolerance=pad_geometry.DEFAULT_TOLERANCE_MM if tolerance is None else tolerance,
        trust_stock_names=trust_stock_names,
    )
    if apply:
        outcomes = _apply(db, outcomes)
    write_report(outcomes, stream if stream is not None else sys.stdout)
    affected = sum(1 for row in outcomes if row.action in (WOULD_CLEAR, CLEARED))
    logger.info(
        "footprint-collapse apply=%s affected=%s flagged=%s reported=%s",
        apply,
        affected,
        sum(1 for row in outcomes if row.action == FLAGGED),
        len(outcomes),
    )
    return affected
