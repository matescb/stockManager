"""Station routes on /api/units — what a flashing or test bench calls (ADR-0038).

A bench knows the code on the unit's label, not its id, so both routes
address the unit by code. With ``GET /api/units/by-code/{code}`` (in
``units.py``) they are the WHOLE surface a ``station``-scoped token may
reach — ``core/deps.py::station_route_allowed`` is the allow-list. Full
tokens and the session cookie may call them too.

* ``POST /by-code/{code}/events`` — one bench event through
  ``domain/units/station.py::record_bench_event``: kinds fw_flashed,
  test_result, state_changed, identifier_added, note; ``idempotency_key``
  required; ``occurred_at`` bounded; the station name recorded (defaulting
  to a station token's label).
* ``POST /by-code/{code}/attachments`` — upload a test report (PDF / image)
  onto the unit through the attachments domain; a ``test_result`` event
  then names it in ``payload.attachment_id``.
"""

from __future__ import annotations

from typing import Any, NoReturn

from fastapi import APIRouter, File, Form, Request, UploadFile, status
from pydantic import Field

from app.api.routes.attachments import store_upload
from app.api.routes.units import serialize_event
from app.core.deps import CurrentUser, CurrentWorkspace, DbSession
from app.core.errors import raise_http
from app.core.responses import ok
from app.domain.audit.service import log as _audit_log
from app.domain.units import service as units
from app.domain.units import station
from app.domain.units.schemas import _EventMeta

router = APIRouter()


class BenchEventIn(_EventMeta):
    kind: station.BenchEventKind
    payload: dict[str, Any] = Field(default_factory=dict)
    # Required here: a bench retries on a timeout, and the retry must not
    # record a second flash.
    idempotency_key: str = Field(min_length=1, max_length=200)


def _raise(exc: units.UnitError) -> NoReturn:
    raise_http(exc.status, exc.code, exc.message, **exc.extra)


def bench_actor(request: Request, user, station_name: str | None) -> units.Actor:
    """The actor of a bench request. A station token's label names the
    station when the request does not."""
    token = getattr(request.state, "api_token", None)
    if station_name is None and token is not None and token.scope == "station":
        station_name = token.label[:100]
    return units.Actor(
        user_id=user.id, token_id=getattr(token, "id", None), station=station_name
    )


def _unit(db, ws_id, code: str):
    try:
        return station.unit_by_code(db, workspace_id=ws_id, code=code)
    except units.UnitError as exc:
        _raise(exc)


@router.post("/by-code/{code}/events", status_code=status.HTTP_201_CREATED)
def post_bench_event(
    code: str,
    payload: BenchEventIn,
    request: Request,
    db: DbSession,
    ws: CurrentWorkspace,
    user: CurrentUser,
):
    unit = _unit(db, ws.id, code)
    body = dict(payload.payload)
    if payload.comment:
        body["comment"] = payload.comment
    try:
        event, replayed = station.record_bench_event(
            db,
            workspace_id=ws.id,
            unit=unit,
            kind=payload.kind,
            payload=body,
            actor=bench_actor(request, user, payload.station),
            idempotency_key=payload.idempotency_key,
            occurred_at=payload.occurred_at,
        )
    except units.UnitError as exc:
        _raise(exc)
    if not replayed:
        _audit_log(
            db,
            ws=ws,
            user=user,
            action="unit.event_recorded",
            target_type="unit",
            target_ids=[unit.id],
            comment=f"kind={payload.kind}",
        )
    return ok({"event": serialize_event(event), "replayed": replayed})


@router.post("/by-code/{code}/attachments", status_code=status.HTTP_201_CREATED)
async def upload_bench_attachment(
    code: str,
    db: DbSession,
    ws: CurrentWorkspace,
    user: CurrentUser,
    file: UploadFile = File(...),
    file_type: str = Form("test_report"),
):
    unit = _unit(db, ws.id, code)
    row = await store_upload(
        db, ws, user, object_type="unit", object_id=unit.id, file_type=file_type[:40],
        file=file,
    )
    _audit_log(
        db,
        ws=ws,
        user=user,
        action="unit.attachment_added",
        target_type="unit",
        target_ids=[unit.id, row.id],
        comment=f"file_type={row.file_type}",
    )
    return ok(
        {
            "id": str(row.id),
            "unit_id": str(unit.id),
            "file_name": row.file_name,
            "file_type": row.file_type,
            "mime_type": row.mime_type,
            "size_bytes": row.size_bytes,
        }
    )
