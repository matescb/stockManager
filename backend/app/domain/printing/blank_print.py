"""Printing blank (pre-printed) sticker batches.

The glue between ``codes.service`` (which mints a batch of codes that name
nothing yet) and ``label_batch.print_codes`` (which renders a code list on a
template in rows and queues one ``batch_blank`` job per row). A batch is
printed when it is minted (``POST /api/codes/blank`` with ``print: true``)
and can be re-printed any time (``POST /api/codes/blank/{batch_id}/print``)
— a jammed roll, a second copy, or only the stickers nobody used yet.

Template choice: an explicit ``template_id`` wins; otherwise the label kind
picks the named roll template seeded by ``ensure_defaults`` — ``bag`` ->
"Bag sticker 25x25", ``board`` -> "Board label 10x5, 6 across". A workspace
that never seeded them gets them seeded here (audited), so the first print
does not dead-end on "seed the defaults first".

``printed_at`` on the codes is stamped when a row is PRINTED: each row's
job targets the codes on it, and ``print_service`` stamps them when the
printer accepted the row. A row held for another roll, or failed because
the printer was unreachable, leaves its codes unprinted — so the batch list
never reports a roll that never came out. Every query filters by ``ws.id``;
nothing here commits.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

from fastapi import status
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.errors import ErrorCodes, raise_http
from app.domain.audit.service import log as audit_log
from app.domain.codes import service as codes_service
from app.domain.codes.models import ObjectCode
from app.domain.printing import label_batch, label_render, template_service
from app.domain.printing.default_templates import BAG_STICKER_NAME, BOARD_LABEL_NAME
from app.domain.printing.models import LabelTemplate, PrintJob
from app.domain.users.models import User
from app.domain.workspaces.models import Workspace

# label_kind -> the named roll template it prints on by default.
LABEL_KIND_TEMPLATES: dict[str, str] = {
    "bag": BAG_STICKER_NAME,
    "board": BOARD_LABEL_NAME,
}

# How many batches the batch list returns; a workspace prints a roll at a
# time, so this is years of history.
BATCH_LIST_MAX = 200


def template_for_kind(
    db: Session,
    *,
    ws: Workspace,
    user: User,
    label_kind: str,
    template_id: UUID | None,
    request_id: str | None = None,
) -> LabelTemplate:
    """The template a blank batch prints on.

    ``template_id`` given: that template of this workspace (404 otherwise).
    Not given: the label kind's named roll template, seeding the built-in
    templates first when it is missing.
    """
    if template_id is not None:
        return template_service.get_template(db, ws=ws, template_id=template_id)
    name = LABEL_KIND_TEMPLATES.get(label_kind)
    if name is None:
        raise_http(
            status.HTTP_400_BAD_REQUEST,
            ErrorCodes.LABEL_TEMPLATE_INVALID,
            f"no default template for label kind {label_kind!r}; pass template_id",
        )
    template = template_service.find_by_name(db, ws=ws, name=name)
    if template is not None:
        return template
    _rows, created = template_service.ensure_defaults(db, ws=ws)
    if created:
        audit_log(
            db,
            ws=ws,
            user=user,
            action="label_template.defaults_seeded",
            target_type="label_template",
            target_ids=[row.id for row in created],
            comment=f"created={len(created)} for=blank_print",
            request_id=request_id,
        )
    template = template_service.find_by_name(db, ws=ws, name=name)
    if template is None:  # pragma: no cover - ensure_defaults always seeds it
        raise_http(
            status.HTTP_404_NOT_FOUND,
            ErrorCodes.LABEL_TEMPLATE_NOT_FOUND,
            f"no {name!r} template",
        )
    return template


def print_blank_codes(
    db: Session,
    *,
    ws: Workspace,
    user: User,
    template: LabelTemplate,
    codes: list[ObjectCode],
    idempotency_key: str,
    request_id: str | None = None,
) -> list[PrintJob]:
    """Queue ``codes`` on ``template`` in rows (``printed_at`` is stamped
    by the dispatcher once a row prints).

    A template that cannot render one of the codes (a DataMatrix too small)
    or an empty list is a 400 ``label_template.invalid``; the caller's
    transaction then rolls back whatever it minted with it.
    """
    if not codes:
        raise_http(
            status.HTTP_400_BAD_REQUEST,
            ErrorCodes.LABEL_TEMPLATE_INVALID,
            "nothing to print: no codes selected",
        )
    try:
        jobs = label_batch.print_codes(
            db,
            ws,
            template,
            [row.code for row in codes],
            user,
            idempotency_key,
            request_id=request_id,
        )
    except (label_batch.LabelBatchError, label_render.LabelRenderError) as exc:
        raise_http(
            status.HTTP_400_BAD_REQUEST, ErrorCodes.LABEL_TEMPLATE_INVALID, str(exc)
        )
    return jobs


def batch_for_print(
    db: Session,
    *,
    ws: Workspace,
    batch_id: UUID,
    only_unassigned: bool,
) -> tuple[str, list[ObjectCode]]:
    """A batch's label kind and the codes a re-print renders.

    404 ``code.batch_not_found`` when this workspace has no such batch (a
    foreign batch id included). ``only_unassigned`` drops the stickers that
    already name something; the list may then be empty.
    """
    rows = codes_service.batch_codes(db, ws=ws, batch_id=batch_id)
    if not rows:
        raise_http(
            status.HTTP_404_NOT_FOUND,
            ErrorCodes.CODE_BATCH_NOT_FOUND,
            "no such sticker batch",
        )
    label_kind = rows[0].label_kind or ""
    if only_unassigned:
        rows = [row for row in rows if row.entity_id is None]
    return label_kind, rows


def batch_summaries(
    db: Session, *, ws: Workspace, limit: int = BATCH_LIST_MAX
) -> list[dict[str, Any]]:
    """One row per blank batch of this workspace, newest first, with how
    many of its stickers were printed and how many are assigned."""
    assigned = func.count(ObjectCode.entity_id)
    printed = func.count(ObjectCode.printed_at)
    stmt = (
        select(
            ObjectCode.batch_id,
            func.min(ObjectCode.label_kind).label("label_kind"),
            func.count().label("total"),
            assigned.label("assigned"),
            printed.label("printed"),
            func.min(ObjectCode.created_at).label("created_at"),
            func.max(ObjectCode.printed_at).label("last_printed_at"),
        )
        .where(ObjectCode.workspace_id == ws.id, ObjectCode.batch_id.is_not(None))
        .group_by(ObjectCode.batch_id)
        .order_by(func.min(ObjectCode.created_at).desc(), ObjectCode.batch_id)
        .limit(limit)
    )
    return [dict(row._mapping) for row in db.execute(stmt).all()]


__all__ = [
    "BATCH_LIST_MAX",
    "LABEL_KIND_TEMPLATES",
    "batch_for_print",
    "batch_summaries",
    "print_blank_codes",
    "template_for_kind",
]
