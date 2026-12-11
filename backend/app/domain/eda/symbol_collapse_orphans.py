"""`symbol-collapse --archive-orphans`: hosted symbols nothing references.

After the collapse clears a part's own symbol, the row it pointed at is
often referenced by nothing. This half of the job finds those rows and,
on `--apply`, ARCHIVES them — never deletes. Archiving takes an entry out
of the KiCad library and frees its name; `POST /api/eda/symbols/{id}/restore`
brings it back with the same file, because the bytes are content-addressed
and stay on disk.

An active symbol is an orphan when, in its own workspace:

* no `part_eda.symbol_id` points at it — counting ARCHIVED parts too, so
  restoring a part never finds its symbol gone; and
* no category's `default_symbol_id` points at it — archived categories
  included, for the same reason.

`source = 'canonical'` symbols are never orphans: they are the seeded
copy of the official KiCad library (ADR-0037), and an entry no category
names yet (`Crystal_GND24`, a `Conn_01xNN`) is still library content the
owner chose to host.

In a dry run the parts the collapse WOULD clear are passed in as
`ignoring_parts`, so the report lists the symbols the run frees as well
as the ones already unreferenced — the same list `--apply` archives.
"""
from __future__ import annotations

from collections.abc import Collection, Sequence
from dataclasses import dataclass, replace
from uuid import UUID

from sqlalchemy import and_, exists, select
from sqlalchemy.orm import Session

from app.core.time import utcnow
from app.domain.audit.service import log as audit_log
from app.domain.categories.models import PartCategory
from app.domain.eda.models import SOURCE_CANONICAL, EdaSymbol, PartEda
from app.domain.workspaces.models import Workspace

__all__ = [
    "ARCHIVE_AUDIT_ACTION",
    "ARCHIVED",
    "RULE_ORPHAN",
    "WOULD_ARCHIVE",
    "OrphanSymbol",
    "archive_orphans",
    "find_orphans",
]

#: The same action the REST archive route writes, so the audit view reads
#: a job archive and a click in the UI the same way.
ARCHIVE_AUDIT_ACTION = "eda_symbol.archived"
RULE_ORPHAN = "orphan"
WOULD_ARCHIVE = "would_archive"
ARCHIVED = "archived"
_DETAIL = "no part and no category references this symbol"


@dataclass(frozen=True)
class OrphanSymbol:
    workspace_id: UUID
    workspace_name: str
    symbol_id: UUID
    symbol_name: str
    symbol_source: str
    action: str = WOULD_ARCHIVE
    detail: str = _DETAIL

    def as_row(self) -> dict[str, str]:
        return {
            "workspace_id": str(self.workspace_id),
            "workspace_name": self.workspace_name,
            "part_id": "",
            "part_name": "",
            "category": "",
            "symbol_id": str(self.symbol_id),
            "symbol_name": self.symbol_name,
            "symbol_source": self.symbol_source,
            "before": "",
            "after": "",
            "rule": RULE_ORPHAN,
            "action": self.action,
            "detail": self.detail,
        }


def find_orphans(
    db: Session,
    *,
    workspace_id: UUID | None,
    ignoring_parts: Collection[UUID] = (),
) -> list[OrphanSymbol]:
    """Active, non-canonical symbols no part and no category references."""
    part_ref = (
        select(PartEda.id)
        .where(PartEda.symbol_id == EdaSymbol.id)
        .where(PartEda.workspace_id == EdaSymbol.workspace_id)
    )
    if ignoring_parts:
        part_ref = part_ref.where(PartEda.part_id.not_in(sorted(ignoring_parts)))
    category_ref = (
        select(PartCategory.id)
        .where(PartCategory.default_symbol_id == EdaSymbol.id)
        .where(PartCategory.workspace_id == EdaSymbol.workspace_id)
    )
    stmt = (
        select(
            Workspace.id,
            Workspace.name,
            EdaSymbol.id,
            EdaSymbol.name,
            EdaSymbol.source,
        )
        .join(Workspace, Workspace.id == EdaSymbol.workspace_id)
        .where(EdaSymbol.archived_at.is_(None))
        .where(EdaSymbol.source != SOURCE_CANONICAL)
        .where(~exists(part_ref.correlate(EdaSymbol)))
        .where(~exists(category_ref.correlate(EdaSymbol)))
        .order_by(Workspace.name.asc(), EdaSymbol.name.asc(), EdaSymbol.id.asc())
    )
    if workspace_id is not None:
        stmt = stmt.where(EdaSymbol.workspace_id == workspace_id)
    return [
        OrphanSymbol(
            workspace_id=ws_id,
            workspace_name=ws_name,
            symbol_id=symbol_id,
            symbol_name=name,
            symbol_source=source,
        )
        for ws_id, ws_name, symbol_id, name, source in db.execute(stmt)
    ]


def _archive_one_workspace(
    db: Session, *, ws: Workspace, rows: Sequence[OrphanSymbol]
) -> list[OrphanSymbol]:
    ids = [row.symbol_id for row in rows]
    symbols = {
        symbol.id: symbol
        for symbol in db.execute(
            select(EdaSymbol)
            .where(EdaSymbol.workspace_id == ws.id)
            .where(and_(EdaSymbol.id.in_(ids), EdaSymbol.archived_at.is_(None)))
        ).scalars()
    }
    now = utcnow()
    outcomes: list[OrphanSymbol] = []
    archived: list[UUID] = []
    for row in rows:
        symbol = symbols.get(row.symbol_id)
        if symbol is None:
            outcomes.append(replace(row, action="skipped", detail="symbol is gone or archived"))
            continue
        symbol.archived_at = now
        symbol.updated_by = None
        archived.append(symbol.id)
        outcomes.append(replace(row, action=ARCHIVED))
    if archived:
        db.flush()
        audit_log(
            db,
            ws=ws,
            user=None,
            action=ARCHIVE_AUDIT_ACTION,
            target_type="eda_symbol",
            target_ids=archived,
            comment=f"symbol-collapse --archive-orphans archived={len(archived)}",
        )
    return outcomes


def archive_orphans(db: Session, orphans: Sequence[OrphanSymbol]) -> list[OrphanSymbol]:
    """Archive the given orphans, one audit row per workspace."""
    by_workspace: dict[UUID, list[OrphanSymbol]] = {}
    for orphan in orphans:
        by_workspace.setdefault(orphan.workspace_id, []).append(orphan)
    outcomes: list[OrphanSymbol] = []
    for workspace_id, rows in by_workspace.items():
        ws = db.get(Workspace, workspace_id)
        if ws is None:
            outcomes += [replace(r, action="skipped", detail="workspace is gone") for r in rows]
            continue
        outcomes += _archive_one_workspace(db, ws=ws, rows=rows)
    return outcomes
