"""The `cad-wire` job: point each wired category at its canonical CAD.

For every `(category path, class)` in `data/cad_canonical_wiring.toml`
it sets `part_categories.default_symbol_id` to the hosted symbol whose
name is that class's canonical symbol, and fills the category's OWN
`category_package_footprints` rows (`package code -> hosted footprint`)
from the class's footprint list. Per class and per category: a
capacitor category is never given a resistor's footprint, even where the
pads match, because each class keeps its own body and 3D model.

The hosted entries are the ones `scripts/cad_canonical_seed.py` uploads
with `source='canonical'`. **A canonical NAME held by some other hosted
entry** (a vendor zip's `R`, a hand-uploaded `SOT-23`) is reported as
`name_held` and not wired: the owner decides what that row is.
`--adopt-name-held` wires it anyway and says so in the report.

Timid, like `category-seed`: it fills a NULL `default_symbol_id` and
creates missing map rows. A category whose default symbol or package
row already points somewhere else is reported as `kept`, never
overwritten, so the job needs no `--report` to be undone. Dry run by
default; one audit row per category it changes.
"""
from __future__ import annotations

import csv
import logging
import sys
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace
from typing import TextIO
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.csv_safety import safe_row
from app.domain.audit.service import log as audit_log
from app.domain.categories.cad_canonical import CanonicalLibrary, load_library
from app.domain.categories.models import CategoryPackageFootprint, PartCategory
from app.domain.categories.service import CategoryIndex, category_index, split_category_path
from app.domain.eda.models import SOURCE_CANONICAL, EdaFootprint, EdaSymbol
from app.domain.workspaces.models import Workspace

logger = logging.getLogger(__name__)

__all__ = [
    "AUDIT_ACTION",
    "CSV_COLUMNS",
    "KEPT",
    "MISSING",
    "NAME_HELD",
    "NO_CATEGORY",
    "SET",
    "UNCHANGED",
    "WOULD_SET",
    "WireRow",
    "run_cad_wire",
]

AUDIT_ACTION = "category.cad_wired"
CSV_COLUMNS = (
    "workspace_id",
    "category",
    "class",
    "kind",
    "package",
    "entry",
    "action",
    "reason",
)
WOULD_SET = "would_set"
SET = "set"
UNCHANGED = "unchanged"
KEPT = "kept"
MISSING = "missing"
NAME_HELD = "name_held"
NO_CATEGORY = "no_category"

_SYMBOL = "symbol"
_FOOTPRINT = "footprint"


@dataclass(frozen=True)
class WireRow:
    workspace_id: UUID
    category: str
    cls: str
    kind: str
    package: str
    entry: str
    action: str
    reason: str = ""
    # Not in the CSV: what the apply pass writes.
    category_id: UUID | None = None
    entry_id: UUID | None = None

    def as_row(self) -> dict[str, str]:
        return {
            "workspace_id": str(self.workspace_id),
            "category": self.category,
            "class": self.cls,
            "kind": self.kind,
            "package": self.package,
            "entry": self.entry,
            "action": self.action,
            "reason": self.reason,
        }


def _workspaces(db: Session, workspace_id: UUID | None) -> list[Workspace]:
    if workspace_id is not None and db.get(Workspace, workspace_id) is None:
        raise LookupError(f"no workspace with id {workspace_id}")
    stmt = select(Workspace).order_by(Workspace.name.asc(), Workspace.id.asc())
    if workspace_id is not None:
        stmt = stmt.where(Workspace.id == workspace_id)
    return list(db.execute(stmt).scalars())


def _resolve(index: CategoryIndex, path: str) -> PartCategory | None:
    """A wiring path: its first segment by name ANYWHERE in the tree (a
    seed root may sit under the user's own umbrella, as `category-seed`
    allows), the rest as children. Ambiguous names resolve to nothing."""
    segments = [s.casefold() for s in split_category_path(path)]
    if not segments:
        return None
    active = [row for row in index.rows_by_id.values() if row.archived_at is None]
    found = [row for row in active if row.name.casefold() == segments[0]]
    for segment in segments[1:]:
        if len(found) != 1:
            return None
        children = index.active_children.get(found[0].id, [])
        found = [row for row in children if row.name.casefold() == segment]
    return found[0] if len(found) == 1 else None


def _hosted(db: Session, model, ws_id: UUID) -> dict[str, object]:
    return {
        row.name: row
        for row in db.execute(
            select(model).where(model.workspace_id == ws_id).where(model.archived_at.is_(None))
        ).scalars()
    }


def _own_map(db: Session, ws_id: UUID, category_id: UUID) -> dict[str, CategoryPackageFootprint]:
    return {
        row.package.upper(): row
        for row in db.execute(
            select(CategoryPackageFootprint)
            .where(CategoryPackageFootprint.workspace_id == ws_id)
            .where(CategoryPackageFootprint.category_id == category_id)
        ).scalars()
    }


def _decide(base: WireRow, entry, current: UUID | None, adopt: bool) -> WireRow:
    """The verdict for one symbol or one package slot."""
    if entry is None:
        return replace(
            base,
            action=MISSING,
            reason="no hosted entry of this name; run scripts/cad_canonical_seed.py",
        )
    adopted = entry.source != SOURCE_CANONICAL
    if adopted and not adopt:
        return replace(
            base,
            action=NAME_HELD,
            reason=f"held by a source={entry.source} entry; --adopt-name-held wires it",
        )
    if current == entry.id:
        return replace(base, action=UNCHANGED)
    if current is not None:
        return replace(base, action=KEPT, reason="already points at another entry")
    reason = f"adopting a source={entry.source} entry" if adopted else ""
    return replace(base, action=WOULD_SET, reason=reason, entry_id=entry.id)


def _plan_workspace(
    db: Session, ws: Workspace, library: CanonicalLibrary, *, adopt: bool
) -> list[WireRow]:
    index = category_index(db, ws_id=ws.id)
    symbols = _hosted(db, EdaSymbol, ws.id)
    footprints = _hosted(db, EdaFootprint, ws.id)
    rows: list[WireRow] = []
    for path, cls in library.wiring:
        category = _resolve(index, path)
        if category is None:
            rows.append(
                WireRow(ws.id, path, cls, "", "", "", NO_CATEGORY, "run category-seed first")
            )
            continue
        label = index.paths.get(category.id, path)
        symbol_name = library.symbols.get(cls)
        if symbol_name is not None:
            base = WireRow(ws.id, label, cls, _SYMBOL, "", symbol_name, "", "", category.id)
            rows.append(
                _decide(base, symbols.get(symbol_name), category.default_symbol_id, adopt)
            )
        own = _own_map(db, ws.id, category.id)
        for package, name in library.footprints.get(cls, ()):
            mapped = own.get(package.upper())
            current = mapped.footprint_id if mapped is not None else None
            base = WireRow(ws.id, label, cls, _FOOTPRINT, package, name, "", "", category.id)
            rows.append(_decide(base, footprints.get(name), current, adopt))
    return rows


def _apply_workspace(db: Session, ws: Workspace, rows: Sequence[WireRow]) -> list[WireRow]:
    out: list[WireRow] = []
    changed: dict[UUID, list[str]] = {}
    for row in rows:
        if row.action != WOULD_SET:
            out.append(row)
            continue
        if row.kind == _SYMBOL:
            category = db.get(PartCategory, row.category_id)
            category.default_symbol_id = row.entry_id
        else:
            db.add(
                CategoryPackageFootprint(
                    workspace_id=ws.id,
                    category_id=row.category_id,
                    package=row.package,
                    footprint_id=row.entry_id,
                    created_by=None,
                )
            )
        changed.setdefault(row.category_id, []).append(row.package or f"symbol={row.entry}")
        out.append(replace(row, action=SET))
    db.flush()
    for category_id, what in changed.items():
        audit_log(
            db,
            ws=ws,
            user=None,
            action=AUDIT_ACTION,
            target_type="category",
            target_ids=[category_id],
            comment="wired " + ", ".join(what),
        )
    return out


def write_report(rows: Iterable[WireRow], stream: TextIO) -> None:
    writer = csv.DictWriter(stream, fieldnames=list(CSV_COLUMNS), lineterminator="\n")
    writer.writeheader()
    for row in rows:
        writer.writerow(safe_row(row.as_row()))


def run_cad_wire(
    db: Session,
    *,
    apply: bool = False,
    workspace_id: UUID | None = None,
    adopt_name_held: bool = False,
    stream: TextIO | None = None,
    library: CanonicalLibrary | None = None,
) -> int:
    """`run_job` entry point. Returns the writes made (or, dry, planned)."""
    library = library or load_library()
    report: list[WireRow] = []
    for ws in _workspaces(db, workspace_id):
        planned = _plan_workspace(db, ws, library, adopt=adopt_name_held)
        report += _apply_workspace(db, ws, planned) if apply else planned
    write_report(report, stream if stream is not None else sys.stdout)
    affected = sum(1 for row in report if row.action in (WOULD_SET, SET))
    logger.info(
        "cad-wire apply=%s affected=%s name_held=%s missing=%s",
        apply,
        affected,
        sum(1 for row in report if row.action == NAME_HELD),
        sum(1 for row in report if row.action == MISSING),
    )
    return affected
