"""Unit secrets + secret recipients (ADR-0038 — the server stores what it cannot read).

Two routers:

* ``recipients_router`` at ``/api/secret-recipients`` — the workspace's age
  recipients (YubiKeys). Any member reads; owner/admin add and archive,
  from a browser session only (an API token is refused).
* ``router`` at ``/api/units`` — ``…/secrets`` on a unit, addressed by id
  or by code. Any member may add a secret (flashing stations post them)
  and list metadata; only owner/admin may fetch ciphertext, and every
  fetch writes a ``unit_secret.fetched`` audit row.

Ciphertext appears in exactly one response: the ``/ciphertext`` route.
Audit comments carry the secret kind only. See
``docs/runbooks/unit-secrets.md``.
"""

from __future__ import annotations

from typing import Any, NoReturn
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request, Response, status

from app.core.deps import (
    CurrentUser,
    CurrentWorkspace,
    DbSession,
    forbid_api_token,
    require_role,
    require_secrets_scope,
)
from app.core.errors import ErrorCodes, raise_http
from app.core.responses import ok
from app.domain.audit.service import log as _audit_log
from app.domain.codes import service as codes_service
from app.domain.units import secrets as secrets_service
from app.domain.units import service as units
from app.domain.units.models import Unit
from app.domain.units.schemas import SecretIn, SecretRecipientIn

recipients_router = APIRouter()
router = APIRouter()

# The recipient list decides who every future secret is encrypted to, so
# changing it is credential administration: a browser session, never an
# API token (core/deps.py::forbid_api_token). A leaked bench token could
# otherwise add its own key and read every later `secret put`.
_ADMIN_SESSION = [Depends(require_role("admin")), Depends(forbid_api_token)]
# Ciphertext in or out: a browser session, or a token minted for exactly
# this (`scope='secrets'`, what `sm-unit` holds). An ordinary `full`
# token — an agent's, a script's, an MCP client's — is refused, so a leak
# of one cannot download every device key's ciphertext or replace it.
_SECRETS_CREDENTIAL = [Depends(require_secrets_scope)]
_ADMIN_SECRETS = [Depends(require_role("admin")), Depends(require_secrets_scope)]


def _raise(exc: units.UnitError) -> NoReturn:
    raise_http(exc.status, exc.code, exc.message, **exc.extra)


# --- recipients ----------------------------------------------------------------------


@recipients_router.get("")
def list_secret_recipients(
    db: DbSession,
    ws: CurrentWorkspace,
    archived: bool | None = Query(default=False),
):
    rows = secrets_service.list_recipients(db, workspace_id=ws.id, archived=archived)
    return ok([secrets_service.serialize_recipient(r) for r in rows])


@recipients_router.post("", status_code=status.HTTP_201_CREATED, dependencies=_ADMIN_SESSION)
def add_secret_recipient(
    payload: SecretRecipientIn, db: DbSession, ws: CurrentWorkspace, user: CurrentUser
):
    try:
        row = secrets_service.create_recipient(
            db, ws=ws, user_id=user.id, name=payload.name, age_recipient=payload.age_recipient
        )
    except units.UnitError as exc:
        _raise(exc)
    _audit_log(
        db,
        ws=ws,
        user=user,
        action="secret_recipient.added",
        target_type="secret_recipient",
        target_ids=[row.id],
    )
    return ok(secrets_service.serialize_recipient(row))


@recipients_router.delete("/{recipient_id}", dependencies=_ADMIN_SESSION)
def archive_secret_recipient(
    recipient_id: UUID, db: DbSession, ws: CurrentWorkspace, user: CurrentUser
):
    try:
        row = secrets_service.archive_recipient(
            db, workspace_id=ws.id, recipient_id=recipient_id, user_id=user.id
        )
    except units.UnitError as exc:
        _raise(exc)
    _audit_log(
        db,
        ws=ws,
        user=user,
        action="secret_recipient.archived",
        target_type="secret_recipient",
        target_ids=[row.id],
    )
    return ok(secrets_service.serialize_recipient(row))


# --- unit secrets ----------------------------------------------------------------------


def _unit(db, ws_id: UUID, unit_id: UUID) -> Unit:
    try:
        return units.get_unit(db, workspace_id=ws_id, unit_id=unit_id)
    except units.UnitError as exc:
        _raise(exc)


def _unit_by_code(db, ws, code: str) -> Unit:
    row = codes_service.resolve(db, ws=ws, code=code)
    if row.entity_type != "unit":
        raise_http(status.HTTP_404_NOT_FOUND, ErrorCodes.UNIT_NOT_FOUND, "unit not found")
    return _unit(db, ws.id, row.entity_id)


def _metadata(db, ws_id: UUID, unit: Unit) -> list[dict[str, Any]]:
    rows = secrets_service.list_secrets(db, workspace_id=ws_id, unit_id=unit.id)
    recipients = secrets_service.recipients_by_secret(
        db, workspace_id=ws_id, secret_ids=[s.id for s in rows]
    )
    return [secrets_service.serialize_secret(s, recipients[s.id]) for s in rows]


def _add(db, ws, user, request: Request, unit: Unit, payload: SecretIn) -> dict[str, Any]:
    token = getattr(request.state, "api_token", None)
    actor = units.Actor(
        user_id=user.id, token_id=getattr(token, "id", None), station=payload.station
    )
    try:
        secret, previous = secrets_service.add_secret(
            db,
            workspace_id=ws.id,
            unit=unit,
            kind=payload.kind,
            label=payload.label or "",
            ciphertext=payload.ciphertext,
            recipient_ids=payload.recipient_ids,
            actor=actor,
        )
    except units.UnitError as exc:
        _raise(exc)
    _audit_log(
        db,
        ws=ws,
        user=user,
        action="unit_secret.added",
        target_type="unit_secret",
        target_ids=[secret.id, unit.id],
        comment=f"kind={secret.kind}" + (" superseded=1" if previous is not None else ""),
    )
    recipients = secrets_service.recipients_by_secret(
        db, workspace_id=ws.id, secret_ids=[secret.id]
    )
    out = secrets_service.serialize_secret(secret, recipients[secret.id])
    out["superseded_id"] = str(previous.id) if previous is not None else None
    return out


def _ciphertext(db, ws, user, response: Response, unit: Unit, secret_id: UUID) -> dict[str, str]:
    try:
        secret, ciphertext = secrets_service.fetch_ciphertext(
            db, workspace_id=ws.id, unit_id=unit.id, secret_id=secret_id
        )
    except units.UnitError as exc:
        _raise(exc)
    # No unit_event for a read — the audit row is the record of the fetch.
    _audit_log(
        db,
        ws=ws,
        user=user,
        action="unit_secret.fetched",
        target_type="unit_secret",
        target_ids=[secret.id, unit.id],
        comment=f"kind={secret.kind}",
    )
    response.headers["Cache-Control"] = "no-store"
    return {"ciphertext": ciphertext}


@router.get("/{unit_id}/secrets")
def list_unit_secrets(unit_id: UUID, db: DbSession, ws: CurrentWorkspace):
    return ok(_metadata(db, ws.id, _unit(db, ws.id, unit_id)))


@router.get("/by-code/{code}/secrets")
def list_unit_secrets_by_code(code: str, db: DbSession, ws: CurrentWorkspace):
    return ok(_metadata(db, ws.id, _unit_by_code(db, ws, code)))


@router.post(
    "/{unit_id}/secrets",
    status_code=status.HTTP_201_CREATED,
    dependencies=_SECRETS_CREDENTIAL,
)
def add_unit_secret(
    unit_id: UUID,
    payload: SecretIn,
    request: Request,
    db: DbSession,
    ws: CurrentWorkspace,
    user: CurrentUser,
):
    return ok(_add(db, ws, user, request, _unit(db, ws.id, unit_id), payload))


@router.post(
    "/by-code/{code}/secrets",
    status_code=status.HTTP_201_CREATED,
    dependencies=_SECRETS_CREDENTIAL,
)
def add_unit_secret_by_code(
    code: str,
    payload: SecretIn,
    request: Request,
    db: DbSession,
    ws: CurrentWorkspace,
    user: CurrentUser,
):
    return ok(_add(db, ws, user, request, _unit_by_code(db, ws, code), payload))


@router.get("/{unit_id}/secrets/{secret_id}/ciphertext", dependencies=_ADMIN_SECRETS)
def get_unit_secret_ciphertext(
    unit_id: UUID,
    secret_id: UUID,
    response: Response,
    db: DbSession,
    ws: CurrentWorkspace,
    user: CurrentUser,
):
    return ok(_ciphertext(db, ws, user, response, _unit(db, ws.id, unit_id), secret_id))


@router.get("/by-code/{code}/secrets/{secret_id}/ciphertext", dependencies=_ADMIN_SECRETS)
def get_unit_secret_ciphertext_by_code(
    code: str,
    secret_id: UUID,
    response: Response,
    db: DbSession,
    ws: CurrentWorkspace,
    user: CurrentUser,
):
    return ok(_ciphertext(db, ws, user, response, _unit_by_code(db, ws, code), secret_id))
