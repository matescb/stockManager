"""Universal object codes — `/api/codes`.

Workspace-scoped endpoints:

* `POST /api/codes` — get-or-create the short code for one object.
  Minting is lazy: nothing has a code until someone asks for one (which
  in practice means "until someone prints a label for it").
* `GET /api/codes/{code}` — the scan path. Resolves a code back to
  `{entity_type, entity_id}` so the client can navigate to the object;
  a blank sticker resolves with `state: "unassigned"`.
* `POST /api/codes/blank` — mint a batch of blank codes for pre-printed
  stickers; `GET /api/codes/blank` lists them.
* `POST /api/codes/{code}/assign` — bind a blank code to an object, once.

Thin routes: the generator, the normaliser and every query live in
`app/domain/codes/service.py`. Writes are member-gated by `_member_gate`
in `main.py` and rate-limited per workspace.
"""
from __future__ import annotations

from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Query, Request

from app.core.deps import CurrentUser, CurrentWorkspace, DbSession
from app.core.ratelimit import limiter, workspace_key
from app.core.responses import Envelope, ok
from app.domain.audit.service import log as _audit_log
from app.domain.codes import service as codes_service
from app.domain.codes.schemas import BlankBatchOut, BlankMintIn, ObjectCodeIn, ObjectCodeOut

router = APIRouter()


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
    print run. The batch id is what printing and listing key on."""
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
        request_id=getattr(request.state, "request_id", None),
    )
    return ok(BlankBatchOut(
        batch_id=batch_id,
        label_kind=payload.label_kind,
        codes=[ObjectCodeOut.model_validate(r) for r in rows],
    ))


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
