"""The `category-refine` job: move parts filed under a seed ROOT into
the seed LEAF they belong in (parametric CAD plan, phase 2 item 6).

Provider import files a part one level up when the leaf it wanted did
not exist yet (`resolve_category_path_or_root`), so a workspace that has
since run `category-seed` holds eighty parts under a bare *Capacitors*
next to an empty *Ceramic*. A bare root has no symbol and no package
map, so those parts get no canonical CAD at all. This job reads each
one's stored provider description and canonical specs, asks
`refine_rules.refine` which leaf they name, and moves the part there.

**What it will not touch**

* A part filed anywhere BELOW a seed root. Only `category_id == root`
  is a candidate; a leaf (or any deeper category) is somebody's
  decision, and this job never second-guesses it.
* A part whose evidence is ambiguous or absent. It stays put and the
  report says why — a wrong leaf is worse than the root.
* A leaf the workspace has not got. The report says to run
  `category-seed`; this job creates nothing.
* Archived parts and archived categories.

The CSV has one row per candidate part (`would_move` / `moved` /
`stayed`) and then the GAP LIST: every active part in a parametric class
(after the moves) with no usable canonical `package` spec, which is the
list of parts the package map can never give a footprint to.

Dry run by default. `--apply` rewrites `parts.category_id` in place, so
the job requires `--report`: the CSV's `before` column is the rollback
record. One audit row per moved part.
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
from app.domain.categories.models import PartCategory
from app.domain.categories.refine_rules import (
    DESCRIPTION_SPEC_KEYS,
    PARAMETRIC_CLASSES,
    SPEC_KEY_LEAF_KEYS,
    refine,
    seed_leaves,
)
from app.domain.categories.seed_tables import SEED_CATEGORIES
from app.domain.categories.service import CategoryIndex, category_index
from app.domain.custom_fields.models import CustomField
from app.domain.eda import package_code
from app.domain.parts.models import Part
from app.domain.parts.spec_class import component_class_for
from app.domain.workspaces.models import Workspace

logger = logging.getLogger(__name__)

__all__ = [
    "AUDIT_ACTION",
    "CSV_COLUMNS",
    "GAP",
    "MOVED",
    "STAYED",
    "WOULD_MOVE",
    "RefineRow",
    "run_category_refine",
]

AUDIT_ACTION = "part.category_refined"
CSV_COLUMNS = (
    "workspace_id",
    "part_id",
    "part_name",
    "mpn",
    "action",
    "before",
    "after",
    "rule",
    "reason",
)
WOULD_MOVE = "would_move"
MOVED = "moved"
STAYED = "stayed"
GAP = "no_package"

_IN_CHUNK = 500
_PACKAGE_KEY = "package"
_ROOTS: tuple[str, ...] = tuple(
    seed.name for seed in SEED_CATEGORIES if seed.parent is None and seed_leaves(seed.name)
)


@dataclass(frozen=True)
class RefineRow:
    workspace_id: UUID
    part_id: UUID
    part_name: str
    mpn: str | None
    action: str
    before: str
    after: str = ""
    rule: str = ""
    reason: str = ""
    # Not in the CSV: the leaf row the apply pass writes.
    leaf_id: UUID | None = None

    def as_row(self) -> dict[str, str]:
        return {
            "workspace_id": str(self.workspace_id),
            "part_id": str(self.part_id),
            "part_name": self.part_name,
            "mpn": self.mpn or "",
            "action": self.action,
            "before": self.before,
            "after": self.after,
            "rule": self.rule,
            "reason": self.reason,
        }


def _workspaces(db: Session, workspace_id: UUID | None) -> list[Workspace]:
    if workspace_id is not None and db.get(Workspace, workspace_id) is None:
        # Same contract as the other operator jobs: a typo'd UUID is a
        # usage error (exit 2), never a header-only "nothing to do".
        raise LookupError(f"no workspace with id {workspace_id}")
    stmt = select(Workspace).order_by(Workspace.name.asc(), Workspace.id.asc())
    if workspace_id is not None:
        stmt = stmt.where(Workspace.id == workspace_id)
    return list(db.execute(stmt).scalars())


def _named(rows: Iterable[PartCategory], name: str) -> list[PartCategory]:
    wanted = name.casefold()
    return [row for row in rows if row.name.casefold() == wanted]


def _seed_roots(index: CategoryIndex) -> list[tuple[str, PartCategory, dict[str, PartCategory]]]:
    """`(seed root name, root row, {leaf name: leaf row})` per seed root
    the workspace has exactly one active row for. Matched by name
    anywhere in the tree, as `category-seed` matches it."""
    active = [row for row in index.rows_by_id.values() if row.archived_at is None]
    out = []
    for name in _ROOTS:
        matches = _named(active, name)
        if len(matches) != 1:
            if matches:
                logger.warning(
                    "category-refine: %d categories named %r; skipped", len(matches), name
                )
            continue
        root = matches[0]
        children = index.active_children.get(root.id, [])
        leaves: dict[str, PartCategory] = {}
        for leaf in seed_leaves(name):
            found = _named(children, leaf)
            if len(found) == 1:
                leaves[leaf] = found[0]
        out.append((name, root, leaves))
    return out


def _specs(
    db: Session, *, ws_id: UUID, part_ids: Sequence[UUID], keys: Iterable[str]
) -> dict[UUID, dict[str, str]]:
    """`part_id -> {canonical key: value}` for the given keys, active rows."""
    wanted = tuple(keys)
    out: dict[UUID, dict[str, str]] = {}
    for start in range(0, len(part_ids), _IN_CHUNK):
        chunk = part_ids[start : start + _IN_CHUNK]
        rows = db.execute(
            select(CustomField.object_id, CustomField.key, CustomField.value)
            .where(CustomField.workspace_id == ws_id)
            .where(CustomField.object_type == "part")
            .where(CustomField.object_id.in_(chunk))
            .where(CustomField.archived_at.is_(None))
            .where(CustomField.key.in_(wanted))
        )
        for object_id, key, value in rows:
            if value and value.strip():
                out.setdefault(object_id, {})[key] = value.strip()
    return out


def _active_parts(db: Session, *, ws_id: UUID, category_ids: Sequence[UUID]) -> list[Part]:
    if not category_ids:
        return []
    return list(
        db.execute(
            select(Part)
            .where(Part.workspace_id == ws_id)
            .where(Part.archived_at.is_(None))
            .where(Part.category_id.in_(category_ids))
            .order_by(Part.name.asc(), Part.id.asc())
        ).scalars()
    )


def _plan_workspace(db: Session, ws: Workspace, index: CategoryIndex) -> list[RefineRow]:
    roots = _seed_roots(index)
    by_root = {root.id: (name, leaves) for name, root, leaves in roots}
    parts = _active_parts(db, ws_id=ws.id, category_ids=list(by_root))
    specs = _specs(
        db,
        ws_id=ws.id,
        part_ids=[part.id for part in parts],
        keys=DESCRIPTION_SPEC_KEYS + SPEC_KEY_LEAF_KEYS,
    )
    rows: list[RefineRow] = []
    for part in parts:
        root_name, leaves = by_root[part.category_id]
        before = index.paths.get(part.category_id, root_name)
        base = RefineRow(ws.id, part.id, part.name, part.mpn, STAYED, before)
        verdict = refine(root_name, description=part.description, specs=specs.get(part.id, {}))
        if verdict.leaf is None:
            rows.append(replace(base, reason=verdict.reason))
            continue
        leaf = leaves.get(verdict.leaf)
        if leaf is None:
            rows.append(
                replace(
                    base,
                    rule=verdict.rule,
                    reason=f'no "{verdict.leaf}" under "{before}"; run category-seed first',
                )
            )
            continue
        rows.append(
            replace(
                base,
                action=WOULD_MOVE,
                after=index.paths.get(leaf.id, verdict.leaf),
                rule=verdict.rule,
                leaf_id=leaf.id,
            )
        )
    return rows


def _apply_workspace(db: Session, ws: Workspace, rows: Sequence[RefineRow]) -> list[RefineRow]:
    moves = {row.part_id: row for row in rows if row.action == WOULD_MOVE}
    parts: dict[UUID, Part] = {}
    if moves:
        parts = {
            part.id: part
            for part in db.execute(
                select(Part).where(Part.workspace_id == ws.id).where(Part.id.in_(list(moves)))
            ).scalars()
        }
    out: list[RefineRow] = []
    for row in rows:
        if row.action != WOULD_MOVE:
            out.append(row)
            continue
        part = parts.get(row.part_id)
        if part is None or part.category_id == row.leaf_id:
            out.append(replace(row, action=STAYED, reason="part changed during the run"))
            continue
        part.category_id = row.leaf_id
        part.updated_by = None
        db.flush()
        audit_log(
            db,
            ws=ws,
            user=None,
            action=AUDIT_ACTION,
            target_type="part",
            target_ids=[part.id],
            comment=f"category {row.before} -> {row.after} ({row.rule})",
        )
        out.append(replace(row, action=MOVED))
    return out


def _gap_rows(
    db: Session, ws: Workspace, index: CategoryIndex, planned: Sequence[RefineRow]
) -> list[RefineRow]:
    """Parametric-class parts (after the planned moves) with no usable
    canonical `package` spec — the parts no package map can serve."""
    landing = {row.part_id: row.leaf_id for row in planned if row.leaf_id is not None}
    parametric = {
        cid
        for cid, path in index.paths.items()
        if index.rows_by_id[cid].archived_at is None
        and component_class_for(path) in PARAMETRIC_CLASSES
    }
    # Every refinable root is itself parametric or (Transistors) its
    # leaves are not, so the parts filed in a parametric category NOW
    # are a superset of the ones there after the moves.
    candidates = _active_parts(db, ws_id=ws.id, category_ids=sorted(parametric, key=str))
    packages = _specs(
        db, ws_id=ws.id, part_ids=[part.id for part in candidates], keys=(_PACKAGE_KEY,)
    )
    rows: list[RefineRow] = []
    for part in sorted(candidates, key=lambda p: (p.name, str(p.id))):
        category_id = landing.get(part.id, part.category_id)
        if category_id not in parametric:
            continue
        value = packages.get(part.id, {}).get(_PACKAGE_KEY)
        if value is None:
            reason = "no package spec"
        elif not package_code.candidates(value):
            reason = f'package "{value}" is not a package code'
        else:
            continue
        path = index.paths.get(category_id, "")
        rows.append(
            RefineRow(ws.id, part.id, part.name, part.mpn, GAP, path, reason=reason)
        )
    return rows


def write_report(rows: Iterable[RefineRow], stream: TextIO) -> None:
    writer = csv.DictWriter(stream, fieldnames=list(CSV_COLUMNS), lineterminator="\n")
    writer.writeheader()
    for row in rows:
        writer.writerow(safe_row(row.as_row()))


def run_category_refine(
    db: Session,
    *,
    apply: bool = False,
    workspace_id: UUID | None = None,
    stream: TextIO | None = None,
) -> int:
    """`run_job` entry point. Returns the parts moved (or, dry, movable)."""
    report: list[RefineRow] = []
    for ws in _workspaces(db, workspace_id):
        index = category_index(db, ws_id=ws.id)
        planned = _plan_workspace(db, ws, index)
        outcome = _apply_workspace(db, ws, planned) if apply else planned
        report += outcome
        report += _gap_rows(db, ws, index, planned)
    write_report(report, stream if stream is not None else sys.stdout)
    affected = sum(1 for row in report if row.action in (WOULD_MOVE, MOVED))
    logger.info(
        "category-refine apply=%s moved=%s stayed=%s gaps=%s",
        apply,
        affected,
        sum(1 for row in report if row.action == STAYED),
        sum(1 for row in report if row.action == GAP),
    )
    return affected
