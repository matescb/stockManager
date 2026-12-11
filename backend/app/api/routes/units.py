"""/api/units — individually tracked items (ADR-0038).

Every state-, firmware- or whereabouts-changing route goes through
``domain/units/service.py::record_event``; the convenience posts
(/move, /state, /install, /remove, /identifiers) are thin wrappers over it.
A replayed ``idempotency_key`` returns the original event, writes nothing
and logs no audit row.
"""

from __future__ import annotations

from typing import Any, NoReturn
from uuid import UUID

from fastapi import APIRouter, Query, Request, status
from sqlalchemy import or_, select

from app.core.deps import CurrentUser, CurrentWorkspace, DbSession
from app.core.errors import ErrorCodes, raise_http
from app.core.responses import ok
from app.domain.audit.service import log as _audit_log
from app.domain.codes import service as codes_service
from app.domain.codes.models import ObjectCode
from app.domain.units import service as units
from app.domain.units.models import (
    Place,
    Unit,
    UnitEvent,
    UnitIdentifier,
    UnitKind,
    UnitState,
)
from app.domain.units.schemas import (
    IdentifierIn,
    InstallIn,
    MoveIn,
    RemoveIn,
    StateIn,
    UnitEventIn,
    UnitIn,
    UnitPatch,
)

router = APIRouter()

# Moving a unit to a place of one of these kinds offers an ABCL snapshot.
ABCL_SNAPSHOT_PLACE_KINDS = frozenset({"customer", "site"})


def _raise(exc: units.UnitError) -> NoReturn:
    raise_http(exc.status, exc.code, exc.message, **exc.extra)


def _actor(request: Request, user, station: str | None) -> units.Actor:
    token = getattr(request.state, "api_token", None)
    return units.Actor(
        user_id=user.id, token_id=getattr(token, "id", None), station=station
    )


def _id(value: UUID | None) -> str | None:
    return str(value) if value is not None else None


def serialize_unit(u: Unit, code: str | None) -> dict[str, Any]:
    return {
        "id": str(u.id),
        "code": code,
        "part_id": _id(u.part_id),
        "kind": u.kind,
        "hw_revision": u.hw_revision,
        "state": u.state,
        "source_lot_id": _id(u.source_lot_id),
        "source_order_entry_id": _id(u.source_order_entry_id),
        "source_build_id": _id(u.source_build_id),
        "storage_location_id": _id(u.storage_location_id),
        "place_id": _id(u.place_id),
        "parent_unit_id": _id(u.parent_unit_id),
        "fw_version": u.fw_version,
        "fw_image_sha256": u.fw_image_sha256,
        "note": u.note,
        "archived_at": u.archived_at.isoformat() if u.archived_at else None,
        "created_at": u.created_at.isoformat() if u.created_at else None,
    }


def serialize_event(e: UnitEvent) -> dict[str, Any]:
    return {
        "id": str(e.id),
        "seq": e.seq,
        "unit_id": str(e.unit_id),
        "kind": e.kind,
        "payload": e.payload,
        "occurred_at": e.occurred_at.isoformat(),
        "recorded_at": e.recorded_at.isoformat(),
        "actor_user_id": _id(e.actor_user_id),
        "actor_token_id": _id(e.actor_token_id),
        "station": e.station,
        "idempotency_key": e.idempotency_key,
        "stock_entry_id": _id(e.stock_entry_id),
    }


def _get(db, ws_id: UUID, unit_id: UUID) -> Unit:
    try:
        return units.get_unit(db, workspace_id=ws_id, unit_id=unit_id)
    except units.UnitError as exc:
        _raise(exc)


def _detail(db, ws_id: UUID, unit: Unit) -> dict[str, Any]:
    children = units.children_of(db, workspace_id=ws_id, unit_id=unit.id)
    codes = units.codes_for(
        db, workspace_id=ws_id, unit_ids=[unit.id, *(c.id for c in children)]
    )
    where = units.effective_whereabouts(db, workspace_id=ws_id, unit=unit)
    out = serialize_unit(unit, codes.get(unit.id))
    out["identifiers"] = [
        {"id": str(i.id), "kind": i.kind, "value": i.value}
        for i in units.identifiers_for(db, workspace_id=ws_id, unit_id=unit.id)
    ]
    out["children"] = [serialize_unit(c, codes.get(c.id)) for c in children]
    out["effective_whereabouts"] = {
        "storage_location_id": _id(where["storage_location_id"]),
        "place_id": _id(where["place_id"]),
        "via_parent_unit_ids": [str(x) for x in where["via_parent_unit_ids"]],
    }
    return out


def _record(
    db,
    ws,
    user,
    request: Request,
    unit: Unit,
    kind: str,
    payload: dict[str, Any],
    meta,
    action: str,
) -> dict[str, Any]:
    """record_event + one audit row (none on an idempotent replay)."""
    if meta.comment:
        payload = {**payload, "comment": meta.comment}
    try:
        event, replayed = units.record_event(
            db,
            workspace_id=ws.id,
            unit=unit,
            kind=kind,
            payload=payload,
            actor=_actor(request, user, meta.station),
            occurred_at=meta.occurred_at,
            idempotency_key=meta.idempotency_key,
        )
    except units.UnitError as exc:
        _raise(exc)
    if not replayed:
        _audit_log(
            db,
            ws=ws,
            user=user,
            action=action,
            target_type="unit",
            target_ids=[unit.id],
            comment=f"kind={kind}",
        )
    return {"event": serialize_event(event), "replayed": replayed}


@router.get("")
def list_units(
    db: DbSession,
    ws: CurrentWorkspace,
    state: UnitState | None = Query(default=None),
    kind: UnitKind | None = Query(default=None),
    part_id: UUID | None = Query(default=None),
    place_id: UUID | None = Query(default=None),
    storage_location_id: UUID | None = Query(default=None),
    parent_unit_id: UUID | None = Query(default=None),
    q: str | None = Query(default=None, max_length=200),
    archived: bool = Query(default=False),
    limit: int = Query(default=200, ge=1, le=1000),
):
    stmt = select(Unit).where(Unit.workspace_id == ws.id)
    stmt = stmt.where(Unit.archived_at.is_not(None) if archived else Unit.archived_at.is_(None))
    for column, value in (
        (Unit.state, state),
        (Unit.kind, kind),
        (Unit.part_id, part_id),
        (Unit.place_id, place_id),
        (Unit.storage_location_id, storage_location_id),
        (Unit.parent_unit_id, parent_unit_id),
    ):
        if value is not None:
            stmt = stmt.where(column == value)
    if q:
        like = f"%{q}%"
        code_hit = select(ObjectCode.entity_id).where(
            ObjectCode.workspace_id == ws.id,
            ObjectCode.entity_type == "unit",
            ObjectCode.code == codes_service.normalize_code(q),
        )
        ident_hit = select(UnitIdentifier.unit_id).where(
            UnitIdentifier.workspace_id == ws.id, UnitIdentifier.value.ilike(like)
        )
        stmt = stmt.where(
            or_(
                Unit.id.in_(code_hit),
                Unit.id.in_(ident_hit),
                Unit.hw_revision.ilike(like),
                Unit.note.ilike(like),
                Unit.fw_version.ilike(like),
            )
        )
    rows = list(db.execute(stmt.order_by(Unit.created_at.desc()).limit(limit)).scalars())
    codes = units.codes_for(db, workspace_id=ws.id, unit_ids=[u.id for u in rows])
    return ok([serialize_unit(u, codes.get(u.id)) for u in rows])


@router.post("", status_code=status.HTTP_201_CREATED)
def create_unit(
    payload: UnitIn, request: Request, db: DbSession, ws: CurrentWorkspace, user: CurrentUser
):
    try:
        unit, replayed = units.create_unit(
            db, ws=ws, data=payload, actor=_actor(request, user, payload.station)
        )
    except units.UnitError as exc:
        _raise(exc)
    if not replayed:
        _audit_log(
            db, ws=ws, user=user, action="unit.created", target_type="unit", target_ids=[unit.id]
        )
    out = _detail(db, ws.id, unit)
    out["replayed"] = replayed
    return ok(out)


@router.get("/by-code/{code}")
def get_unit_by_code(code: str, db: DbSession, ws: CurrentWorkspace):
    row = codes_service.resolve(db, ws=ws, code=code)
    if row.entity_type != "unit":
        raise_http(status.HTTP_404_NOT_FOUND, ErrorCodes.UNIT_NOT_FOUND, "unit not found")
    return ok(_detail(db, ws.id, _get(db, ws.id, row.entity_id)))


@router.get("/{unit_id}")
def get_unit(unit_id: UUID, db: DbSession, ws: CurrentWorkspace):
    return ok(_detail(db, ws.id, _get(db, ws.id, unit_id)))


@router.patch("/{unit_id}")
def patch_unit(
    unit_id: UUID, payload: UnitPatch, db: DbSession, ws: CurrentWorkspace, user: CurrentUser
):
    unit = _get(db, ws.id, unit_id)
    data = payload.model_dump(exclude_unset=True)
    for key, value in data.items():
        setattr(unit, key, value)
    unit.updated_by = user.id
    db.flush()
    _audit_log(
        db,
        ws=ws,
        user=user,
        action="unit.updated",
        target_type="unit",
        target_ids=[unit.id],
        comment="fields=" + ",".join(sorted(data)),
    )
    return ok(_detail(db, ws.id, unit))


@router.get("/{unit_id}/events")
def list_unit_events(unit_id: UUID, db: DbSession, ws: CurrentWorkspace):
    unit = _get(db, ws.id, unit_id)
    events = units.list_events(db, workspace_id=ws.id, unit_id=unit.id)
    return ok([serialize_event(e) for e in events])


@router.post("/{unit_id}/events", status_code=status.HTTP_201_CREATED)
def post_unit_event(
    unit_id: UUID,
    payload: UnitEventIn,
    request: Request,
    db: DbSession,
    ws: CurrentWorkspace,
    user: CurrentUser,
):
    unit = _get(db, ws.id, unit_id)
    return ok(
        _record(db, ws, user, request, unit, payload.kind, payload.payload, payload,
                "unit.event_recorded")
    )


@router.post("/{unit_id}/move")
def move_unit(
    unit_id: UUID,
    payload: MoveIn,
    request: Request,
    db: DbSession,
    ws: CurrentWorkspace,
    user: CurrentUser,
):
    unit = _get(db, ws.id, unit_id)
    body = {
        "storage_location_id": _id(payload.storage_location_id),
        "place_id": _id(payload.place_id),
    }
    out = _record(db, ws, user, request, unit, "moved", body, payload, "unit.moved")
    # Shipping a device to a customer or site is when its as-built list
    # should be frozen. Offered, not taken: the client decides and posts
    # /api/units/{id}/abcl/snapshots.
    place_kind = (
        db.execute(
            select(Place.kind).where(Place.id == payload.place_id, Place.workspace_id == ws.id)
        ).scalar_one_or_none()
        if payload.place_id
        else None
    )
    out["abcl_snapshot_suggested"] = place_kind in ABCL_SNAPSHOT_PLACE_KINDS
    return ok(out)


@router.post("/{unit_id}/state")
def set_unit_state(
    unit_id: UUID,
    payload: StateIn,
    request: Request,
    db: DbSession,
    ws: CurrentWorkspace,
    user: CurrentUser,
):
    unit = _get(db, ws.id, unit_id)
    body = {"to": payload.state}
    return ok(
        _record(db, ws, user, request, unit, "state_changed", body, payload, "unit.state_changed")
    )


@router.post("/{unit_id}/install")
def install_child(
    unit_id: UUID,
    payload: InstallIn,
    request: Request,
    db: DbSession,
    ws: CurrentWorkspace,
    user: CurrentUser,
):
    """Install ``child_unit_id`` into this unit. The event lands on the child."""
    parent = _get(db, ws.id, unit_id)
    child = _get(db, ws.id, payload.child_unit_id)
    body = {"parent_unit_id": str(parent.id)}
    return ok(_record(db, ws, user, request, child, "installed", body, payload, "unit.installed"))


@router.post("/{unit_id}/remove")
def remove_child(
    unit_id: UUID,
    payload: RemoveIn,
    request: Request,
    db: DbSession,
    ws: CurrentWorkspace,
    user: CurrentUser,
):
    """Take ``child_unit_id`` out of this unit, to storage, a place or bare stock."""
    parent = _get(db, ws.id, unit_id)
    child = _get(db, ws.id, payload.child_unit_id)
    if child.parent_unit_id != parent.id:
        raise_http(
            status.HTTP_409_CONFLICT,
            ErrorCodes.UNIT_CONFLICT,
            "child is not installed in this unit",
        )
    body = {
        "storage_location_id": _id(payload.storage_location_id),
        "place_id": _id(payload.place_id),
    }
    return ok(_record(db, ws, user, request, child, "removed", body, payload, "unit.removed"))


@router.post("/{unit_id}/identifiers", status_code=status.HTTP_201_CREATED)
def add_unit_identifier(
    unit_id: UUID,
    payload: IdentifierIn,
    request: Request,
    db: DbSession,
    ws: CurrentWorkspace,
    user: CurrentUser,
):
    unit = _get(db, ws.id, unit_id)
    try:
        row, replayed = units.add_identifier(
            db,
            workspace_id=ws.id,
            unit=unit,
            kind=payload.kind,
            value=payload.value,
            actor=_actor(request, user, payload.station),
            occurred_at=payload.occurred_at,
            idempotency_key=payload.idempotency_key,
        )
    except units.UnitError as exc:
        _raise(exc)
    if not replayed:
        _audit_log(
            db,
            ws=ws,
            user=user,
            action="unit.identifier_added",
            target_type="unit",
            target_ids=[unit.id],
            comment=f"kind={payload.kind}",
        )
    return ok({"id": str(row.id), "kind": row.kind, "value": row.value, "replayed": replayed})
