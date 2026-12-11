"""Universal object codes — `/api/codes`.

Workspace-scoped endpoints:

* `POST /api/codes` — get-or-create the short code for one object.
  Minting is lazy: nothing has a code until someone asks for one (which
  in practice means "until someone prints a label for it").
* `GET /api/codes/{code}` — the scan path. Resolves a code back to
  `{entity_type, entity_id}` so the client can navigate to the object;
  a blank sticker resolves with `state: "unassigned"`.
* `POST /api/codes/blank` — mint a batch of blank codes for pre-printed
  stickers (`print: true` also queues it on the printer); `GET
  /api/codes/blank` lists the codes, `GET /api/codes/blank/batches` the
  batches with printed / assigned counts, and `POST
  /api/codes/blank/{batch_id}/print` re-prints one.
* `POST /api/codes/{code}/assign` — bind a blank code to an object, once.

Thin routes: the generator, the normaliser and every query live in
`app/domain/codes/service.py`. Writes are member-gated by `_member_gate`
in `main.py` and rate-limited per workspace.
"""
from __future__ import annotations

from typing import Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Query, Request, status

from app.core.deps import CurrentUser, CurrentWorkspace, DbSession, require_role
from app.core.ratelimit import limiter, workspace_key
from app.core.responses import Envelope, ok
from app.domain.audit.service import log as _audit_log
from app.domain.codes import service as codes_service
from app.domain.codes.schemas import (
    BlankBatchOut,
    BlankBatchSummary,
    BlankMintIn,
    BlankPrintIn,
    ObjectCodeIn,
    ObjectCodeOut,
)
from app.domain.printing import blank_print
from app.domain.printing.schemas import QueuedOut

router = APIRouter()

# Printing is admin+ everywhere (`/api/printing`, `/api/label-templates`);
# minting a blank batch WITHOUT printing stays member-level.
_require_admin = require_role("admin")


def _request_id(request: Request) -> str | None:
    return getattr(request.state, "request_id", None)


@router.post("")
@limiter.limit("60/minute", key_func=workspace_key)
def mint_code(
    request: Request,
    payload: ObjectCodeIn,
    db: DbSession,
    ws: CurrentWorkspace,
    user: CurrentUser,
) -> Envelope[ObjectCodeOut]:
    """Return this object's code, minting one on first call.

    Idempotent — calling twice yields the same code, and only the call
    that actually minted writes an audit row. Returns 200 rather than 201
    for the same reason: most calls create nothing.
    """
    row, created = codes_service.mint_or_get(
        db,
        ws=ws,
        entity_type=payload.entity_type,
        entity_id=payload.entity_id,
    )
    if created:
        # A code is printed on a label, not a credential — but the audit
        # comment stays a low-sensitivity summary per the CLAUDE.md
        # audit invariant, so it records *what kind of thing* got a code,
        # not the code itself. The row id is in `target_ids`.
        _audit_log(
            db,
            ws=ws,
            user=user,
            action="object_code.minted",
            target_type="object_code",
            target_ids=[row.id, payload.entity_id],
            comment=f"entity_type={payload.entity_type}",
            request_id=getattr(request.state, "request_id", None),
        )
    return ok(ObjectCodeOut.model_validate(row))


@router.post("/blank")
@limiter.limit("10/minute", key_func=workspace_key)
def mint_blank_codes(
    request: Request,
    payload: BlankMintIn,
    db: DbSession,
    ws: CurrentWorkspace,
    user: CurrentUser,
) -> Envelope[BlankBatchOut]:
    """Mint ``count`` codes that name nothing yet — one sticker roll's
    print run. The batch id is what printing and listing key on.

    ``print: true`` also queues the batch on the printer (admin+, like every
    print route): on ``template_id``, or the label kind's roll template. A
    template that cannot render the codes is a 400 and nothing is minted.
    """
    request_id = _request_id(request)
    template = None
    if payload.print:
        _require_admin(user, ws, db)
        template = blank_print.template_for_kind(
            db,
            ws=ws,
            user=user,
            label_kind=payload.label_kind,
            template_id=payload.template_id,
            request_id=request_id,
        )
    batch_id, rows = codes_service.mint_blank(
        db, ws=ws, count=payload.count, label_kind=payload.label_kind, user=user
    )
    _audit_log(
        db,
        ws=ws,
        user=user,
        action="code.blank_minted",
        target_type="object_code_batch",
        target_ids=[batch_id],
        comment=f"count={payload.count}, label_kind={payload.label_kind}",
        request_id=request_id,
    )
    queued = None
    if template is not None:
        jobs = blank_print.print_blank_codes(
            db,
            ws=ws,
            user=user,
            template=template,
            codes=rows,
            idempotency_key=f"blank:{batch_id}",
            request_id=request_id,
        )
        queued = QueuedOut.from_jobs(jobs)
        # Re-read: printed_at was stamped by a bulk UPDATE.
        rows = codes_service.batch_codes(db, ws=ws, batch_id=batch_id, reload=True)
    return ok(BlankBatchOut(
        batch_id=batch_id,
        label_kind=payload.label_kind,
        codes=[ObjectCodeOut.model_validate(r) for r in rows],
        print=queued,
    ))


@router.get("/blank/batches")
def list_blank_batches(
    db: DbSession,
    ws: CurrentWorkspace,
) -> Envelope[list[BlankBatchSummary]]:
    """Blank batches, newest first, with printed / assigned counts."""
    return ok([
        BlankBatchSummary(**row) for row in blank_print.batch_summaries(db, ws=ws)
    ])


@router.post(
    "/blank/{batch_id}/print",
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[Depends(require_role("admin"))],
)
@limiter.limit("20/minute", key_func=workspace_key)
def print_blank_batch(
    request: Request,
    batch_id: UUID,
    payload: BlankPrintIn,
    db: DbSession,
    ws: CurrentWorkspace,
    user: CurrentUser,
) -> Envelope[QueuedOut]:
    """(Re-)print a blank batch — all of it, or only its unassigned codes.

    202: rows are queued for ``print-dispatch``, and held while another roll
    is loaded. 404 ``code.batch_not_found`` for an unknown or foreign batch.
    """
    request_id = _request_id(request)
    label_kind, codes = blank_print.batch_for_print(
        db, ws=ws, batch_id=batch_id, only_unassigned=payload.only_unassigned
    )
    template = blank_print.template_for_kind(
        db,
        ws=ws,
        user=user,
        label_kind=label_kind,
        template_id=payload.template_id,
        request_id=request_id,
    )
    jobs = blank_print.print_blank_codes(
        db,
        ws=ws,
        user=user,
        template=template,
        codes=codes,
        idempotency_key=payload.idempotency_key or f"blank:{batch_id}:{uuid4().hex}",
        request_id=request_id,
    )
    return ok(QueuedOut.from_jobs(jobs), message="queued")


@router.get("/blank")
def list_blank_codes(
    db: DbSession,
    ws: CurrentWorkspace,
    batch_id: UUID | None = None,
    state: Literal["assigned", "unassigned"] | None = None,
    limit: int = Query(default=codes_service.BLANK_MINT_MAX, ge=1, le=2000),
) -> Envelope[list[ObjectCodeOut]]:
    """Codes minted blank, newest first; filter by batch and/or state."""
    rows = codes_service.list_blank(db, ws=ws, batch_id=batch_id, state=state, limit=limit)
    return ok([ObjectCodeOut.model_validate(r) for r in rows])


@router.post("/{code}/assign")
@limiter.limit("120/minute", key_func=workspace_key)
def assign_code(
    request: Request,
    code: str,
    payload: ObjectCodeIn,
    db: DbSession,
    ws: CurrentWorkspace,
    user: CurrentUser,
) -> Envelope[ObjectCodeOut]:
    """Bind a blank code to an object. 409 when the code is taken or the
    object already has a code (`existing_code` in the body)."""
    row = codes_service.assign(
        db,
        ws=ws,
        code=code,
        entity_type=payload.entity_type,
        entity_id=payload.entity_id,
        user=user,
    )
    _audit_log(
        db,
        ws=ws,
        user=user,
        action="code.assigned",
        target_type="object_code",
        target_ids=[row.id, payload.entity_id],
        comment=f"entity_type={payload.entity_type}",
        request_id=getattr(request.state, "request_id", None),
    )
    return ok(ObjectCodeOut.model_validate(row))


@router.get("/{code}")
@limiter.limit("120/minute", key_func=workspace_key)
def resolve_code(
    request: Request,
    code: str,
    db: DbSession,
    ws: CurrentWorkspace,
) -> Envelope[ObjectCodeOut]:
    """Resolve a scanned code to the object it names.

    404 for unknown, malformed, and other-workspace codes alike — see
    `ErrorCodes.CODE_NOT_FOUND`. A blank code of this workspace answers
    200 with `state: "unassigned"` and null entity fields.
    """
    row = codes_service.resolve(db, ws=ws, code=code)
    return ok(ObjectCodeOut.model_validate(row))
