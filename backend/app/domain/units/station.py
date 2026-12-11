"""Bench events: what a flashing / test station (or an agent) may record.

One function, :func:`record_bench_event`, shared by
``POST /api/units/by-code/{code}/events`` and the MCP ``record_unit_event``
tool, so the two doors cannot drift. It narrows the event kinds to
:data:`BENCH_EVENT_KINDS`, insists on an ``idempotency_key`` (a retried
flash report must not record a second flash), bounds a station-supplied
``occurred_at`` to :data:`OCCURRED_AT_MAX_PAST` / :data:`OCCURRED_AT_MAX_FUTURE`
of the server clock, and hands every state change to
``service.record_event`` — ``identifier_added`` through
``service.add_identifier``, which writes the identifier row with it.
"""

from __future__ import annotations

import datetime
from typing import Any, get_args
from typing import Literal as _Literal
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.time import utcnow
from app.domain.codes import service as codes_service
from app.domain.codes.models import CODE_MAX_LENGTH, ObjectCode
from app.domain.units import service
from app.domain.units.models import IDENTIFIER_KINDS, Unit, UnitEvent

BenchEventKind = _Literal[
    "fw_flashed", "test_result", "state_changed", "identifier_added", "note"
]
BENCH_EVENT_KINDS: tuple[str, ...] = get_args(BenchEventKind)

# A station may buffer reports while the server is unreachable, so a
# backdated occurred_at is normal; a week covers a long weekend offline.
# The future bound only absorbs bench-PC clock skew.
OCCURRED_AT_MAX_PAST = datetime.timedelta(days=7)
OCCURRED_AT_MAX_FUTURE = datetime.timedelta(minutes=5)


def check_occurred_at(
    occurred_at: datetime.datetime | None, *, now: datetime.datetime | None = None
) -> None:
    if occurred_at is None:
        return
    if occurred_at.tzinfo is None:
        raise service.UnitError(422, "unit.invalid", "occurred_at needs a timezone offset")
    now = now or utcnow()
    if occurred_at < now - OCCURRED_AT_MAX_PAST or occurred_at > now + OCCURRED_AT_MAX_FUTURE:
        raise service.UnitError(
            422,
            "unit.invalid",
            "occurred_at must be within 7 days before and 5 minutes after now",
        )


def _identifier_event(
    db: Session, *, workspace_id: UUID, unit_id: UUID, kind: str, value: str
) -> UnitEvent | None:
    return db.execute(
        select(UnitEvent)
        .where(
            UnitEvent.workspace_id == workspace_id,
            UnitEvent.unit_id == unit_id,
            UnitEvent.kind == "identifier_added",
            UnitEvent.payload["kind"].astext == kind,
            UnitEvent.payload["value"].astext == value,
        )
        .order_by(UnitEvent.seq)
        .limit(1)
    ).scalar_one_or_none()


def _add_identifier(
    db: Session,
    *,
    workspace_id: UUID,
    unit: Unit,
    payload: dict[str, Any],
    actor: service.Actor,
    occurred_at: datetime.datetime | None,
    idempotency_key: str,
) -> tuple[UnitEvent, bool]:
    kind = payload.get("kind")
    value = payload.get("value")
    if kind not in IDENTIFIER_KINDS:
        raise service.UnitError(422, "unit.invalid", "payload.kind must be an identifier kind")
    if not isinstance(value, str) or not value.strip() or len(value) > 200:
        raise service.UnitError(
            422, "unit.invalid", "payload.value must be 1-200 characters"
        )
    _row, replayed = service.add_identifier(
        db,
        workspace_id=workspace_id,
        unit=unit,
        kind=kind,
        value=value,
        actor=actor,
        occurred_at=occurred_at,
        idempotency_key=idempotency_key,
    )
    event = _identifier_event(
        db, workspace_id=workspace_id, unit_id=unit.id, kind=kind, value=value.strip()
    )
    if event is None:  # pragma: no cover - add_identifier always writes one
        raise service.UnitError(409, "unit.conflict", "identifier has no event")
    return event, replayed


def record_bench_event(
    db: Session,
    *,
    workspace_id: UUID,
    unit: Unit,
    kind: str,
    payload: dict[str, Any] | None,
    actor: service.Actor,
    idempotency_key: str,
    occurred_at: datetime.datetime | None = None,
) -> tuple[UnitEvent, bool]:
    """Record one bench event. Returns ``(event, replayed)``."""
    if kind not in BENCH_EVENT_KINDS:
        raise service.UnitError(
            422, "unit.invalid", f"kind must be one of {', '.join(BENCH_EVENT_KINDS)}"
        )
    if not idempotency_key:
        raise service.UnitError(422, "unit.invalid", "idempotency_key is required")
    existing = service.find_by_idempotency_key(
        db, workspace_id=workspace_id, idempotency_key=idempotency_key
    )
    if existing is not None:
        if existing.unit_id != unit.id or existing.kind != kind:
            raise service.UnitError(
                409, "unit.conflict", "idempotency_key already used for a different event"
            )
        return existing, True
    check_occurred_at(occurred_at)
    if kind == "identifier_added":
        return _add_identifier(
            db,
            workspace_id=workspace_id,
            unit=unit,
            payload=payload or {},
            actor=actor,
            occurred_at=occurred_at,
            idempotency_key=idempotency_key,
        )
    return service.record_event(
        db,
        workspace_id=workspace_id,
        unit=unit,
        kind=kind,
        payload=payload,
        actor=actor,
        occurred_at=occurred_at,
        idempotency_key=idempotency_key,
    )


def unit_by_code(db: Session, *, workspace_id: UUID, code: str) -> Unit:
    """The unit whose object code is ``code``; UnitError 404 otherwise."""
    normalized = codes_service.normalize_code(code)
    if not normalized or len(normalized) > CODE_MAX_LENGTH:
        raise service.UnitError(404, "unit.not_found", "unit not found")
    entity_id = db.execute(
        select(ObjectCode.entity_id).where(
            ObjectCode.workspace_id == workspace_id,
            ObjectCode.entity_type == "unit",
            ObjectCode.code == normalized,
        )
    ).scalar_one_or_none()
    if entity_id is None:
        raise service.UnitError(404, "unit.not_found", "unit not found")
    return service.get_unit(db, workspace_id=workspace_id, unit_id=entity_id)
