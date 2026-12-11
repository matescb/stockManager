"""`part-rename --strip-role` — take project roles out of part names.

Phase 4b of the parametric CAD plan. Prod has ~53 parts named by their
job on one board (`1M 1% - Return-node bias and servo sense`); the plain
`part-rename` sweep leaves them alone because their head is neither the
MPN nor a canonical name, so it classifies them `free`. This mode asks
the shared detector (`domain/parts/name_roles.py`) instead — the same one
the create/update paths refuse with — and, per part:

* **`role`** → renamed to the category's rendered name when the template
  renders, else to the MPN plus whatever generic function the name had
  (`AMS1117-3.3 LDO for servo board` → `AMS1117-3.3 LDO`);
* **`review`** → listed, never renamed. The detector says `review` when
  it cannot decide, and a bulk rename on a guess is the outcome this job
  must not produce;
* **`clean`** → not in the report.

Nothing is lost, in three places: the old name becomes the part's
`alias` custom field (a `manual` row a provider refresh never touches;
search reads it), the role text is appended ONCE to `notes_markdown` as
`named by role: <role>`, and the CSV keeps both. A part whose `alias`
slot is already taken is skipped (`alias_exists`) — `uq_cf_unique`
allows one, and overwriting it would destroy text.

Same contract as every operator-run job: dry run by default, `--apply`
refused without `--report`, one audit row per workspace with counts and
never names, `run_job` owns the transaction.
"""
from __future__ import annotations

import csv
import logging
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, TextIO
from uuid import UUID

from sqlalchemy.orm import Session

from app.core.csv_safety import neutralise
from app.domain.audit.service import log as audit_log
from app.domain.custom_fields.models import CustomField
from app.domain.parts.models import Part
from app.domain.parts.name_roles import RoleFinding, detect_role, generic_mpn_name
from app.domain.parts.naming import (
    ALIAS_CUSTOM_FIELD_KEY,
    NAME_MAX_LENGTH,
    CanonicalResult,
    canonical_names,
)
from app.domain.parts.services.part_rename import (
    _part_batches,
    _parts_with_an_alias,
    _workspaces,
)

logger = logging.getLogger(__name__)

__all__ = ["NOTE_PREFIX", "STRIP_REPORT_COLUMNS", "StripCounts", "strip_roles"]

STRIP_REPORT_COLUMNS = (
    "workspace_id",
    "part_id",
    "mpn",
    "old_name",
    "new_name",
    "detected_role",
    "rule",
    # `rename` (done on --apply), `review` (listed only) or `skip`.
    "action",
    # Why a `role` was not renamed: `no_target` (no MPN and no rendered
    # name), `alias_exists`, `name_too_long`. Empty otherwise.
    "reason",
)
NOTE_PREFIX = "named by role: "

# `old_name` is the recovery copy of the name the job overwrites, kept
# verbatim as in `part_rename`. `detected_role` is only what the detector
# read out of that name: nothing is restored from it, so it is
# neutralised like any other free text.
_VERBATIM_COLUMNS = frozenset({"old_name"})


@dataclass(frozen=True)
class StripCounts:
    considered: int = 0
    renamed: int = 0
    review: int = 0
    skipped: int = 0

    def __add__(self, other: StripCounts) -> StripCounts:
        return StripCounts(
            self.considered + other.considered,
            self.renamed + other.renamed,
            self.review + other.review,
            self.skipped + other.skipped,
        )

    def as_comment(self) -> str:
        return (
            f"mode=strip_role considered={self.considered} renamed={self.renamed} "
            f"review={self.review} skipped={self.skipped}"
        )


@dataclass(frozen=True)
class _Decision:
    action: str
    new_name: str = ""
    reason: str = ""


class _Report:
    def __init__(self, stream: TextIO | None) -> None:
        self._writer: Any = csv.writer(stream if stream is not None else sys.stdout)
        self._writer.writerow(STRIP_REPORT_COLUMNS)

    def write(
        self, workspace_id: UUID, part: Part, finding: RoleFinding, decision: _Decision
    ) -> None:
        row = [
            str(workspace_id),
            str(part.id),
            part.mpn or "",
            part.name or "",
            decision.new_name,
            finding.role,
            finding.rule,
            decision.action,
            decision.reason,
        ]
        self._writer.writerow(
            [_neutralise(cell, col) for cell, col in zip(row, STRIP_REPORT_COLUMNS)]
        )


def strip_roles(
    db: Session,
    *,
    apply: bool = False,
    workspace_id: UUID | None = None,
    stream: TextIO | None = None,
) -> StripCounts:
    """Report (and on `apply`, do) every role-name rename. Counts back."""
    report = _Report(stream)
    total = StripCounts()
    for workspace in _workspaces(db, workspace_id=workspace_id):
        counts = StripCounts()
        for parts in _part_batches(db, workspace_id=workspace.id):
            counts += _process(
                db, workspace_id=workspace.id, parts=parts, apply=apply, report=report
            )
            if apply:
                db.flush()
        total += counts
        if apply and counts.renamed:
            audit_log(
                db,
                ws=workspace,
                user=None,
                action="part.bulk_renamed",
                target_type="part",
                target_ids=None,
                comment=counts.as_comment(),
            )
    logger.info(
        "job=part-rename mode=%s %s", "apply" if apply else "dry-run", total.as_comment()
    )
    return total


def _process(
    db: Session,
    *,
    workspace_id: UUID,
    parts: Sequence[Part],
    apply: bool,
    report: _Report,
) -> StripCounts:
    results = canonical_names(db, workspace_id=workspace_id, parts=parts)
    with_alias = _parts_with_an_alias(
        db, workspace_id=workspace_id, part_ids=[part.id for part in parts]
    )
    renamed = review = skipped = 0
    for part in parts:
        canonical = results.get(part.id, CanonicalResult()).name
        name = (part.name or "").strip()
        if canonical and name == canonical:
            continue
        finding = detect_role(name, part.mpn)
        if finding.verdict == "clean":
            continue
        if finding.verdict == "review":
            review += 1
            report.write(workspace_id, part, finding, _Decision("review"))
            continue
        decision = _decide(part, finding, canonical, has_alias=part.id in with_alias)
        report.write(workspace_id, part, finding, decision)
        if decision.action == "skip":
            skipped += 1
            continue
        renamed += 1
        if apply:
            _apply(db, workspace_id=workspace_id, part=part, finding=finding,
                   new_name=decision.new_name)
    return StripCounts(len(parts), renamed, review, skipped)


def _decide(
    part: Part, finding: RoleFinding, canonical: str | None, *, has_alias: bool
) -> _Decision:
    target = canonical or generic_mpn_name(finding, part.mpn)
    if not target:
        return _Decision("skip", reason="no_target")
    if len(target) > NAME_MAX_LENGTH:
        return _Decision("skip", target, "name_too_long")
    if has_alias:
        return _Decision("skip", target, "alias_exists")
    return _Decision("rename", target)


def _apply(
    db: Session, *, workspace_id: UUID, part: Part, finding: RoleFinding, new_name: str
) -> None:
    # The alias first, so a failure cannot leave the old name nowhere.
    db.add(
        CustomField(
            workspace_id=workspace_id,
            object_type="part",
            object_id=part.id,
            key=ALIAS_CUSTOM_FIELD_KEY,
            value=part.name,
            source="manual",
        )
    )
    note = f"{NOTE_PREFIX}{finding.role}"
    notes = part.notes_markdown or ""
    if note not in notes:
        part.notes_markdown = f"{notes.rstrip()}\n\n{note}" if notes.strip() else note
    part.name = new_name
    # As in `part_rename._apply`: no system actor to credit; the audit
    # row records that a job did it.
    part.updated_by = None


def _neutralise(cell: str, column: str) -> str:
    """Formula-neutralise a cell, except the recovery copies (verbatim)."""
    if column in _VERBATIM_COLUMNS:
        return cell
    return neutralise(cell)
