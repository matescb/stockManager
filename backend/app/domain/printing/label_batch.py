"""Batch printing of code lists, the DataMatrix sample row, the loaded roll.

The DB half of multi-across printing. Rendering stays in
:mod:`label_render` (pure); this module turns a template plus a list of codes
into ``print_jobs`` rows — one job per ROW of labels, ``kind='batch_blank'``,
the rendered JScript in ``payload`` and the template's media key in ``media``
— which the ``print-dispatch`` cron job ships. Nothing here opens a socket.

Every function filters by ``ws.id``, writes ``db.flush()`` only (the
``get_db`` dependency owns the commit), and audits its own mutation.
"""

from __future__ import annotations

from typing import Any

from fastapi import status
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.errors import ErrorCodes, raise_http
from app.domain.audit.service import log as audit_log
from app.domain.codes.models import CODE_MAX_LENGTH
from app.domain.codes.service import CROCKFORD_ALPHABET, normalize_code
from app.domain.printing import label_render, print_service, template_service
from app.domain.printing.label_render import Cell
from app.domain.printing.media import held_reason, media_key, template_media_key
from app.domain.printing.models import LabelTemplate, PrintJob
from app.domain.printing.sample_sheet import sample_cells
from app.domain.users.models import User
from app.domain.workspaces.models import Workspace

# One request may queue at most this many labels — 100 rows of a 6-across
# roll. Bounded so one call cannot park an unbounded backlog in the ledger.
MAX_CODES_PER_BATCH = 600

# Rows one workspace may have waiting in the print queue at once (queued,
# held for another roll included): a full 1-across batch fits with room to
# spare, and a loop of requests cannot bury the shared printer.
MAX_QUEUED_ROWS_PER_WORKSPACE = 1000

_CODE_CHARS = frozenset(CROCKFORD_ALPHABET)


class LabelBatchError(ValueError):
    """A code list or template the batch path refuses (the route's 400)."""


def normalise_codes(codes: list[str]) -> list[str]:
    """Canonicalise a code list; refuse empty, malformed or duplicate codes.

    Codes go through :func:`codes.service.normalize_code` (upper-case,
    separators dropped, Crockford aliases applied) and must then be 1–16
    characters of the Crockford alphabet. A duplicate is refused rather than
    dropped: two stickers carrying one code would be two bags with one
    identity, which is the mistake this list exists to avoid.
    """
    if not codes:
        raise LabelBatchError("no codes given")
    if len(codes) > MAX_CODES_PER_BATCH:
        raise LabelBatchError(f"at most {MAX_CODES_PER_BATCH} codes per batch")
    out: list[str] = []
    seen: set[str] = set()
    for raw in codes:
        code = normalize_code(str(raw))
        if not code or len(code) > CODE_MAX_LENGTH or not set(code) <= _CODE_CHARS:
            raise LabelBatchError("codes must be 1-16 Crockford base32 characters")
        if code in seen:
            raise LabelBatchError(f"duplicate code {code}")
        seen.add(code)
        out.append(code)
    return out


def _check_queue_room(db: Session, *, ws: Workspace, keys: list[str]) -> None:
    """409 ``printing.queue_full`` when queuing the rows not already queued
    under ``keys`` (an idempotent replay adds none) would take this
    workspace past :data:`MAX_QUEUED_ROWS_PER_WORKSPACE`."""
    existing = db.execute(
        select(func.count()).where(
            PrintJob.workspace_id == ws.id, PrintJob.idempotency_key.in_(keys)
        )
    ).scalar_one()
    new_rows = len(keys) - existing
    if new_rows <= 0:
        return
    waiting = db.execute(
        select(func.count()).where(
            PrintJob.workspace_id == ws.id,
            PrintJob.status == print_service.STATUS_QUEUED,
        )
    ).scalar_one()
    if waiting + new_rows > MAX_QUEUED_ROWS_PER_WORKSPACE:
        raise_http(
            status.HTTP_409_CONFLICT,
            ErrorCodes.PRINTING_QUEUE_FULL,
            f"the print queue already holds {waiting} rows for this workspace "
            f"(at most {MAX_QUEUED_ROWS_PER_WORKSPACE}); let it drain first",
        )


def _row_target(
    template: LabelTemplate, row_codes: list[list[str]] | None, index: int
) -> dict[str, str]:
    if row_codes is None:
        return {"target_type": "label_template", "target_id": str(template.id)}
    return {
        "target_type": print_service.TARGET_OBJECT_CODES,
        "target_id": " ".join(row_codes[index]),
    }


def _queue_rows(
    db: Session,
    *,
    ws: Workspace,
    template: LabelTemplate,
    rows: list[str],
    idempotency_key: str,
    row_codes: list[list[str]] | None = None,
) -> tuple[list[PrintJob], int]:
    """One ``batch_blank`` job per rendered row. Returns ``(jobs, created)``.

    Row ``i`` is keyed ``{idempotency_key}:row{i}``, so a retried request
    dedupes row by row to the jobs it already queued. With ``row_codes`` a
    job targets the codes on its row (``print_service.TARGET_OBJECT_CODES``)
    so the dispatcher can stamp their ``printed_at`` once the row actually
    came out of the printer; otherwise it targets the template.
    """
    _check_queue_room(db, ws=ws, keys=[f"{idempotency_key}:row{i}" for i in range(len(rows))])
    media = template_media_key(template)
    reason = held_reason(print_service.loaded_media(db, ws.id), media)
    jobs: list[PrintJob] = []
    created_count = 0
    for index, jscript in enumerate(rows):
        job, created = print_service.get_or_create_job(
            db,
            workspace_id=ws.id,
            idempotency_key=f"{idempotency_key}:row{index}",
            kind=print_service.KIND_BATCH_BLANK,
            **_row_target(template, row_codes, index),
            payload=jscript,
            media=media,
        )
        if created:
            created_count += 1
            if reason is not None:
                # Visible from the moment it is queued, not from the first
                # dispatch pass.
                job.error = reason
        jobs.append(job)
    db.flush()
    return jobs, created_count


def print_codes(
    db: Session,
    ws: Workspace,
    template: LabelTemplate,
    codes: list[str],
    user: User,
    idempotency_key: str,
    *,
    request_id: str | None = None,
) -> list[PrintJob]:
    """Queue ``codes`` on ``template`` in rows of ``template.columns``.

    Each label carries only its code (``template_service.code_context``) —
    the pre-printed-sticker case, where the object is assigned later by
    scanning. Codes are not looked up: a code need not be minted for an
    object yet. Raises :class:`LabelBatchError` for a bad list and
    :class:`label_render.LabelRenderError` for a template that cannot render
    one of them (e.g. a DataMatrix too small for the code).
    """
    if template.workspace_id != ws.id:  # defence in depth; callers resolve via ws
        raise LabelBatchError("template not in this workspace")
    normalised = normalise_codes(codes)
    contexts = [
        template_service.code_context(code, ws=ws, entity_type=template.entity_type)
        for code in normalised
    ]
    rows = label_render.render_rows(template, contexts)
    columns = label_render.row_geometry(template)[0]
    row_codes = [
        normalised[start : start + columns]
        for start in range(0, len(normalised), columns)
    ]
    jobs, created = _queue_rows(
        db,
        ws=ws,
        template=template,
        rows=rows,
        idempotency_key=idempotency_key,
        row_codes=row_codes,
    )
    if created:
        audit_log(
            db,
            ws=ws,
            user=user,
            action="label.codes_queued",
            target_type="label_template",
            target_ids=[template.id, *(job.id for job in jobs)],
            comment=(
                f"codes={len(normalised)} rows={len(rows)} "
                f"media={template_media_key(template)}"
            ),
            request_id=request_id,
        )
    return jobs


def queue_datamatrix_sample(
    db: Session,
    ws: Workspace,
    template: LabelTemplate,
    user: User,
    code: str,
    idempotency_key: str,
    *,
    request_id: str | None = None,
) -> list[PrintJob]:
    """Queue the DataMatrix variant row (``sample_sheet``) on ``template``."""
    if template.workspace_id != ws.id:
        raise LabelBatchError("template not in this workspace")
    (normalised,) = normalise_codes([code])
    context = template_service.code_context(
        normalised, ws=ws, entity_type=template.entity_type
    )
    cells = sample_cells(template, context)
    columns = label_render.row_geometry(template)[0]
    chunks: list[list[Cell]] = [
        cells[start : start + columns] for start in range(0, len(cells), columns)
    ]
    rows = [label_render.render_cells(template, chunk) for chunk in chunks]
    jobs, created = _queue_rows(
        db, ws=ws, template=template, rows=rows, idempotency_key=idempotency_key
    )
    if created:
        audit_log(
            db,
            ws=ws,
            user=user,
            action="label.sample_queued",
            target_type="label_template",
            target_ids=[template.id, *(job.id for job in jobs)],
            comment=f"variants={len(cells)} rows={len(rows)}",
            request_id=request_id,
        )
    return jobs


# ---------------------------------------------------------------------------
# Loaded media
# ---------------------------------------------------------------------------


def set_loaded_media(
    db: Session,
    ws: Workspace,
    user: User,
    media: tuple[float, float, int] | None,
    *,
    request_id: str | None = None,
) -> str | None:
    """Record the roll now in the printer (``None`` clears the setting).

    Returns the stored media key. Held jobs for the new roll go out on the
    next ``print-dispatch`` pass; the dispatcher clears their reason.
    """
    key = None if media is None else media_key(*media)
    previous = ws.loaded_label_media
    if key == previous:
        return key
    ws.loaded_label_media = key
    db.flush()
    audit_log(
        db,
        ws=ws,
        user=user,
        action="printing.media_changed",
        target_type="workspace",
        target_ids=[ws.id],
        comment=f"media={key or 'none'} previous={previous or 'none'}",
        request_id=request_id,
    )
    return key


def queue_summary(db: Session, ws: Workspace) -> list[dict[str, Any]]:
    """Queued, not-yet-shipped jobs of this workspace grouped by media.

    ``held`` is true for a media that is not the loaded roll — those rows are
    what "waiting for media …" means on the print queue.
    """
    loaded = ws.loaded_label_media
    stmt = (
        select(PrintJob.media, func.count())
        .where(
            PrintJob.workspace_id == ws.id,
            PrintJob.status == print_service.STATUS_QUEUED,
            PrintJob.payload.is_not(None),
        )
        .group_by(PrintJob.media)
        .order_by(PrintJob.media)
    )
    return [
        {"media": media, "queued": count, "held": held_reason(loaded, media) is not None}
        for media, count in db.execute(stmt).all()
    ]


__all__ = [
    "LabelBatchError",
    "MAX_CODES_PER_BATCH",
    "MAX_QUEUED_ROWS_PER_WORKSPACE",
    "normalise_codes",
    "print_codes",
    "queue_datamatrix_sample",
    "queue_summary",
    "set_loaded_media",
]
