"""The `footprint-dedupe` job: one hosted entry per land pattern (plan item 10).

Groups the workspace's ACTIVE hosted footprints — or, with `--symbols`,
symbols — whose geometry signature, 3D model reference and class are all
equal (`geometry_dedupe.py` says what each of those means and why class
is in the key: a capacitor and a resistor footprint with the same pads
are never one group). Each group keeps one entry:

1. the `canonical` one, if the group has one;
2. otherwise the one the most parts use;
3. otherwise the oldest, then by name.

Every reference to a duplicate is repointed at the keeper, and the
duplicate is ARCHIVED, never deleted (restore stays possible):

* `part_eda.footprint_id` / `part_eda.symbol_id` — every part, archived
  parts included, so restoring one never resurrects a dangling pointer;
* `category_package_footprints.footprint_id` (footprints);
* `part_categories.default_symbol_id` (symbols);
* `pin_pad_acceptances.footprint_sha256` of the repointed parts
  (footprints only): the signature covers every pad number, type, layer
  and position, so a finding accepted on the duplicate is the same
  finding on the keeper. Where the part already has the same acceptance
  on the keeper's bytes, the duplicate's row is dropped. Symbol
  acceptances are NOT carried over — the pin-pad check also reads pin
  positions and visibility, which the symbol signature leaves out — and
  the report lists them as going stale.
* 3D model links stay where they are: the keeper's model reference is,
  by construction, the same files.

Entries with no class (no part, category or package map says what they
are, or only a category root no class noun names) are listed as
`skipped` when they have a twin, and left alone. So is a group that

* holds two `canonical` entries — one entry per class by construction;
* holds entries whose KiCad names state different classes (`R_…` and
  `C_…` used from one `other:` category);
* is a polarised two-pad land pattern (a diode, LED, electrolytic or
  tantalum: a polarised category, or a name saying so). The copper is
  the same either way round; which pad the silkscreen marks as cathode
  / + is not compared, and folding a pad-2-marked pattern into a
  pad-1-marked one reverses the part at assembly.

Dry run by default. The CSV lists every group, its keeper, every
duplicate and every repoint. `--apply` writes one `audit_log` row per
workspace and kind. A dry run writes nothing; `run_job` rolls it back as
a second guard.
"""
from __future__ import annotations

import csv
import logging
import sys
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from typing import TextIO
from uuid import UUID

from sqlalchemy import and_, delete, select, update
from sqlalchemy.orm import Session

from app.core.csv_safety import safe_row
from app.core.time import utcnow
from app.domain.audit.service import log as audit_log
from app.domain.categories.models import CategoryPackageFootprint, PartCategory
from app.domain.eda import geometry_dedupe as gd
from app.domain.eda.models import SOURCE_CANONICAL, PartEda, PinPadAcceptance
from app.domain.eda.symbol_collapse import assert_workspace_exists
from app.domain.parts.models import Part
from app.domain.workspaces.models import Workspace

logger = logging.getLogger(__name__)

__all__ = ["AUDIT_ACTIONS", "CSV_COLUMNS", "ReportRow", "run_footprint_dedupe"]

AUDIT_ACTIONS = {
    gd.KIND_FOOTPRINT: "eda.footprint_dedupe",
    gd.KIND_SYMBOL: "eda.symbol_dedupe",
}

CSV_COLUMNS = (
    "workspace_id",
    "workspace_name",
    "kind",
    "group",
    "class",
    "models",
    "role",
    "entry_id",
    "entry_name",
    "entry_source",
    "parts_using",
    "target_type",
    "target_id",
    "target_name",
    "action",
    "detail",
)

ROLE_KEEPER, ROLE_DUPLICATE, ROLE_REPOINT, ROLE_SKIPPED = (
    "keeper",
    "duplicate",
    "repoint",
    "skipped",
)
REASON_NO_CLASS = "no part, category or package map says what this entry is"
REASON_TWO_CANONICAL = "two canonical entries: one entry per class by construction"
REASON_NAME_CLASSES = "the entry names state different classes"
REASON_POLAR = (
    "polarised two-pad land pattern: the silkscreen cathode/+ mark is not compared"
)
STALE = "stale"


@dataclass(frozen=True)
class ReportRow:
    workspace_id: UUID
    workspace_name: str
    kind: str
    group: str
    classes: str
    models: str
    role: str
    entry: gd.Entry
    action: str
    target_type: str = ""
    target_id: str = ""
    target_name: str = ""
    detail: str = ""

    def as_row(self) -> dict[str, str]:
        return {
            "workspace_id": str(self.workspace_id),
            "workspace_name": self.workspace_name,
            "kind": self.kind,
            "group": self.group,
            "class": self.classes,
            "models": self.models,
            "role": self.role,
            "entry_id": str(self.entry.id),
            "entry_name": self.entry.name,
            "entry_source": self.entry.source,
            "parts_using": str(self.entry.parts),
            "target_type": self.target_type,
            "target_id": self.target_id,
            "target_name": self.target_name,
            "action": self.action,
            "detail": self.detail,
        }


@dataclass(frozen=True)
class Group:
    keeper: gd.Entry
    duplicates: tuple[gd.Entry, ...]


def _refusal(kind: str, members: list[gd.Entry]) -> str | None:
    """Why a bucket of signature twins must not be merged, or None."""
    if gd.is_classless(members[0].classes):
        return REASON_NO_CLASS
    if sum(m.source == SOURCE_CANONICAL for m in members) > 1:
        return REASON_TWO_CANONICAL
    if len({c for m in members if (c := gd.class_of_name(m.name))}) > 1:
        return REASON_NAME_CLASSES
    if (
        kind == gd.KIND_FOOTPRINT
        and members[0].count == gd.TWO_TERMINAL
        and any(m.polar or gd.polar_name(m.name) for m in members)
    ):
        return REASON_POLAR
    return None


def plan_groups(
    db: Session, *, ws_id: UUID, kind: str
) -> tuple[list[Group], list[tuple[gd.Entry, str]]]:
    """(groups to merge, (twin, why it is left alone) for the rest)."""
    buckets: dict[tuple, list[gd.Entry]] = defaultdict(list)
    for entry in gd.load_entries(db, ws_id=ws_id, kind=kind):
        buckets[entry.key].append(entry)
    groups: list[Group] = []
    skipped: list[tuple[gd.Entry, str]] = []
    for members in buckets.values():
        if len(members) < 2:
            continue
        reason = _refusal(kind, members)
        if reason is not None:
            skipped += [(m, reason) for m in members]
            continue
        ordered = sorted(members, key=gd.keeper_order)
        groups.append(Group(ordered[0], tuple(ordered[1:])))
    groups.sort(key=lambda g: (g.keeper.name, str(g.keeper.id)))
    return groups, skipped


def _part_refs(db: Session, ws_id: UUID, kind: str, dup_ids: list[UUID]):
    fk = gd.PART_FK[kind]
    return db.execute(
        select(fk, Part.id, Part.name)
        .select_from(PartEda)
        .join(Part, and_(Part.id == PartEda.part_id, Part.workspace_id == ws_id))
        .where(PartEda.workspace_id == ws_id)
        .where(fk.in_(dup_ids))
        .order_by(Part.name.asc(), Part.id.asc())
    ).all()


def _category_refs(db: Session, ws_id: UUID, kind: str, dup_ids: list[UUID]):
    if kind == gd.KIND_FOOTPRINT:
        return [
            (fid, row_id, f"{name} / {package}", "category_package_footprint")
            for fid, row_id, name, package in db.execute(
                select(
                    CategoryPackageFootprint.footprint_id,
                    CategoryPackageFootprint.id,
                    PartCategory.name,
                    CategoryPackageFootprint.package,
                )
                .join(
                    PartCategory,
                    and_(
                        PartCategory.id == CategoryPackageFootprint.category_id,
                        PartCategory.workspace_id == ws_id,
                    ),
                )
                .where(CategoryPackageFootprint.workspace_id == ws_id)
                .where(CategoryPackageFootprint.footprint_id.in_(dup_ids))
            )
        ]
    return [
        (sid, cid, name, "category_default_symbol")
        for sid, cid, name in db.execute(
            select(PartCategory.default_symbol_id, PartCategory.id, PartCategory.name)
            .where(PartCategory.workspace_id == ws_id)
            .where(PartCategory.default_symbol_id.in_(dup_ids))
        )
    ]


def _acceptances(db: Session, ws_id: UUID, part_ids: list[UUID], shas: set[str], column):
    if not part_ids or not shas:
        return []
    return list(
        db.execute(
            select(PinPadAcceptance)
            .where(PinPadAcceptance.workspace_id == ws_id)
            .where(PinPadAcceptance.part_id.in_(part_ids))
            .where(column.in_(shas))
        ).scalars()
    )


def _group_rows(ws: Workspace, kind: str, group: Group, *, apply: bool) -> list[ReportRow]:
    base = {
        "workspace_id": ws.id,
        "workspace_name": ws.name,
        "kind": kind,
        "group": group.keeper.digest[:12],
        "classes": "|".join(sorted(group.keeper.classes)),
        "models": "|".join(sorted(group.keeper.models)),
    }
    rows = [ReportRow(**base, role=ROLE_KEEPER, entry=group.keeper, action="keep")]
    rows += [
        ReportRow(
            **base,
            role=ROLE_DUPLICATE,
            entry=dup,
            action="archived" if apply else "would_archive",
            detail=f"keeper={group.keeper.name}",
        )
        for dup in group.duplicates
    ]
    return rows


def _plan_workspace(
    db: Session, ws: Workspace, kind: str, *, apply: bool
) -> tuple[list[ReportRow], list[Group]]:
    groups, skipped = plan_groups(db, ws_id=ws.id, kind=kind)
    rows: list[ReportRow] = []
    for group in groups:
        rows += _group_rows(ws, kind, group, apply=apply)
    rows += [
        ReportRow(
            ws.id, ws.name, kind, e.digest[:12], "|".join(sorted(e.classes)),
            "|".join(sorted(e.models)), ROLE_SKIPPED, e, "skipped", detail=reason,
        )
        for e, reason in skipped
    ]
    return rows, groups


def _repoint_row(ws, kind, group, dup, target_type, target_id, target_name, action, detail=""):
    return ReportRow(
        ws.id, ws.name, kind, group.keeper.digest[:12], "|".join(sorted(group.keeper.classes)),
        "|".join(sorted(group.keeper.models)), ROLE_REPOINT, dup, action,
        target_type, str(target_id), target_name,
        detail or f"{dup.name} -> {group.keeper.name}",
    )


def _repoint(
    db: Session, ws: Workspace, kind: str, groups: list[Group], *, apply: bool
) -> list[ReportRow]:
    """Every reference to a duplicate, repointed on `--apply`."""
    by_dup = {d.id: (g, d) for g in groups for d in g.duplicates}
    if not by_dup:
        return []
    action = "repointed" if apply else "would_repoint"
    dup_ids = list(by_dup)
    fk = gd.PART_FK[kind]
    rows: list[ReportRow] = []
    moved_parts: dict[UUID, list[UUID]] = defaultdict(list)
    for dup_id, part_id, part_name in _part_refs(db, ws.id, kind, dup_ids):
        group, dup = by_dup[dup_id]
        rows.append(_repoint_row(ws, kind, group, dup, "part", part_id, part_name, action))
        moved_parts[dup_id].append(part_id)
    for dup_id, target_id, name, target_type in _category_refs(db, ws.id, kind, dup_ids):
        group, dup = by_dup[dup_id]
        rows.append(_repoint_row(ws, kind, group, dup, target_type, target_id, name, action))
    rows += _acceptance_rows(db, ws, kind, by_dup, moved_parts, apply=apply)
    if not apply:
        return rows
    for dup_id, (group, _dup) in by_dup.items():
        db.execute(
            update(PartEda)
            .where(PartEda.workspace_id == ws.id)
            .where(fk == dup_id)
            .values({fk.key: group.keeper.id})
        )
        if kind == gd.KIND_FOOTPRINT:
            db.execute(
                update(CategoryPackageFootprint)
                .where(CategoryPackageFootprint.workspace_id == ws.id)
                .where(CategoryPackageFootprint.footprint_id == dup_id)
                .values(footprint_id=group.keeper.id, updated_at=utcnow())
            )
        else:
            db.execute(
                update(PartCategory)
                .where(PartCategory.workspace_id == ws.id)
                .where(PartCategory.default_symbol_id == dup_id)
                .values(default_symbol_id=group.keeper.id)
            )
    return rows


def _acceptance_rows(db, ws, kind, by_dup, moved_parts, *, apply: bool) -> list[ReportRow]:
    rows: list[ReportRow] = []
    column = (
        PinPadAcceptance.footprint_sha256
        if kind == gd.KIND_FOOTPRINT
        else PinPadAcceptance.symbol_sha256
    )
    for dup_id, part_ids in moved_parts.items():
        group, dup = by_dup[dup_id]
        if dup.sha256 == group.keeper.sha256:
            continue
        for acc in _acceptances(db, ws.id, part_ids, {dup.sha256}, column):
            target = f"{acc.finding_kind} {acc.number}"
            if kind == gd.KIND_SYMBOL:
                rows.append(_repoint_row(
                    ws, kind, group, dup, "pin_pad_acceptance", acc.id, target, STALE,
                    "symbol acceptance tied to the duplicate's bytes; re-accept on the keeper",
                ))
                continue
            action = "repointed" if apply else "would_repoint"
            rows.append(_repoint_row(
                ws, kind, group, dup, "pin_pad_acceptance", acc.id, target, action
            ))
            if apply:
                _move_acceptance(db, acc, group.keeper.sha256)
    return rows


def _move_acceptance(db: Session, acc: PinPadAcceptance, sha: str) -> None:
    clash = db.execute(
        select(PinPadAcceptance.id)
        .where(PinPadAcceptance.workspace_id == acc.workspace_id)
        .where(PinPadAcceptance.part_id == acc.part_id)
        .where(PinPadAcceptance.symbol_sha256 == acc.symbol_sha256)
        .where(PinPadAcceptance.footprint_sha256 == sha)
        .where(PinPadAcceptance.finding_kind == acc.finding_kind)
        .where(PinPadAcceptance.number == acc.number)
    ).first()
    if clash is not None:
        db.execute(delete(PinPadAcceptance).where(PinPadAcceptance.id == acc.id))
    else:
        acc.footprint_sha256 = sha
    db.flush()


def _archive(db: Session, ws: Workspace, kind: str, groups: list[Group]) -> list[UUID]:
    model = gd.MODELS[kind]
    ids = [d.id for g in groups for d in g.duplicates]
    if not ids:
        return []
    db.execute(
        update(model)
        .where(model.workspace_id == ws.id)
        .where(model.id.in_(ids))
        .where(model.archived_at.is_(None))
        .values(archived_at=utcnow(), updated_by=None)
    )
    return ids


def dedupe_workspace(
    db: Session, ws: Workspace, kind: str, *, apply: bool
) -> list[ReportRow]:
    rows, groups = _plan_workspace(db, ws, kind, apply=apply)
    rows += _repoint(db, ws, kind, groups, apply=apply)
    if apply and groups:
        archived = _archive(db, ws, kind, groups)
        db.flush()
        repointed = sum(1 for r in rows if r.role == ROLE_REPOINT and r.action == "repointed")
        audit_log(
            db,
            ws=ws,
            user=None,
            action=AUDIT_ACTIONS[kind],
            target_type=f"eda_{kind}",
            target_ids=archived,
            comment=f"groups={len(groups)} archived={len(archived)} repointed={repointed}",
        )
    return rows


def write_report(rows: Iterable[ReportRow], stream: TextIO) -> None:
    writer = csv.DictWriter(stream, fieldnames=list(CSV_COLUMNS), lineterminator="\n")
    writer.writeheader()
    for row in rows:
        writer.writerow(safe_row(row.as_row()))


def run_footprint_dedupe(
    db: Session,
    *,
    apply: bool = False,
    workspace_id: UUID | None = None,
    symbols: bool = False,
    stream: TextIO | None = None,
) -> int:
    """`run_job` entry point. Returns the duplicates archived (or, on a
    dry run, that would be)."""
    assert_workspace_exists(db, workspace_id)
    kind = gd.KIND_SYMBOL if symbols else gd.KIND_FOOTPRINT
    stmt = select(Workspace).order_by(Workspace.name.asc(), Workspace.id.asc())
    if workspace_id is not None:
        stmt = stmt.where(Workspace.id == workspace_id)
    rows: list[ReportRow] = []
    for ws in db.execute(stmt).scalars():
        rows += dedupe_workspace(db, ws, kind, apply=apply)
    write_report(rows, stream if stream is not None else sys.stdout)
    affected = sum(1 for r in rows if r.role == ROLE_DUPLICATE)
    logger.info("footprint-dedupe kind=%s apply=%s affected=%s", kind, apply, affected)
    return affected

