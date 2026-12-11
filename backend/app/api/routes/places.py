"""/api/places — customers, sites and repair shops a unit can be at (ADR-0038)."""

from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Query, status
from sqlalchemy import or_, select
from sqlalchemy.exc import IntegrityError

from app.core.deps import CurrentUser, CurrentWorkspace, DbSession
from app.core.errors import ErrorCodes, raise_http
from app.core.responses import ok
from app.core.time import utcnow
from app.domain.audit.service import log as _audit_log
from app.domain.units.models import Place, PlaceKind
from app.domain.units.schemas import PlaceIn, PlacePatch

router = APIRouter()

MAX_PLACE_DEPTH = 16


def serialize_place(p: Place) -> dict:
    return {
        "id": str(p.id),
        "name": p.name,
        "kind": p.kind,
        "parent_place_id": str(p.parent_place_id) if p.parent_place_id else None,
        "note": p.note,
        "archived_at": p.archived_at.isoformat() if p.archived_at else None,
    }


def _get(db, ws_id: UUID, place_id: UUID) -> Place:
    row = db.execute(
        select(Place).where(Place.id == place_id, Place.workspace_id == ws_id)
    ).scalar_one_or_none()
    if row is None:
        raise_http(status.HTTP_404_NOT_FOUND, ErrorCodes.PLACE_NOT_FOUND, "place not found")
    return row


def _check_parent(db, ws_id: UUID, place_id: UUID | None, parent_id: UUID | None) -> None:
    """Parent must be in the workspace, and following it must not lead back."""
    if parent_id is None:
        return
    cursor: UUID | None = parent_id
    for _ in range(MAX_PLACE_DEPTH):
        if cursor is None:
            return
        if place_id is not None and cursor == place_id:
            raise_http(
                status.HTTP_409_CONFLICT,
                ErrorCodes.PLACE_INVALID_PARENT,
                "parent place would create a cycle",
            )
        cursor = _get(db, ws_id, cursor).parent_place_id
    raise_http(
        status.HTTP_409_CONFLICT, ErrorCodes.PLACE_INVALID_PARENT, "place nesting too deep"
    )


def _flush_or_conflict(db, name: str) -> None:
    try:
        with db.begin_nested():
            db.flush()
    except IntegrityError:
        raise_http(
            status.HTTP_409_CONFLICT,
            ErrorCodes.PLACE_NAME_TAKEN,
            "an active place with this name already exists",
            name=name,
        )


@router.get("")
def list_places(
    db: DbSession,
    ws: CurrentWorkspace,
    archived: bool = Query(default=False),
    kind: PlaceKind | None = Query(default=None),
    q: str | None = Query(default=None, max_length=200),
    limit: int = Query(default=200, ge=1, le=1000),
):
    stmt = select(Place).where(Place.workspace_id == ws.id)
    stmt = stmt.where(Place.archived_at.is_not(None) if archived else Place.archived_at.is_(None))
    if kind is not None:
        stmt = stmt.where(Place.kind == kind)
    if q:
        like = f"%{q}%"
        stmt = stmt.where(or_(Place.name.ilike(like), Place.note.ilike(like)))
    rows = db.execute(stmt.order_by(Place.name).limit(limit)).scalars()
    return ok([serialize_place(p) for p in rows])


@router.post("", status_code=status.HTTP_201_CREATED)
def create_place(payload: PlaceIn, db: DbSession, ws: CurrentWorkspace, user: CurrentUser):
    _check_parent(db, ws.id, None, payload.parent_place_id)
    place = Place(
        workspace_id=ws.id,
        name=payload.name.strip(),
        kind=payload.kind,
        parent_place_id=payload.parent_place_id,
        note=payload.note,
        created_by=user.id,
        updated_by=user.id,
    )
    db.add(place)
    _flush_or_conflict(db, place.name)
    _audit_log(
        db, ws=ws, user=user, action="place.created", target_type="place", target_ids=[place.id]
    )
    return ok(serialize_place(place))


@router.get("/{place_id}")
def get_place(place_id: UUID, db: DbSession, ws: CurrentWorkspace):
    return ok(serialize_place(_get(db, ws.id, place_id)))


@router.patch("/{place_id}")
def patch_place(
    place_id: UUID, payload: PlacePatch, db: DbSession, ws: CurrentWorkspace, user: CurrentUser
):
    place = _get(db, ws.id, place_id)
    data = payload.model_dump(exclude_unset=True)
    if "parent_place_id" in data:
        _check_parent(db, ws.id, place.id, data["parent_place_id"])
    for key, value in data.items():
        setattr(place, key, value.strip() if key == "name" and value else value)
    place.updated_by = user.id
    _flush_or_conflict(db, place.name)
    _audit_log(
        db,
        ws=ws,
        user=user,
        action="place.updated",
        target_type="place",
        target_ids=[place.id],
        comment="fields=" + ",".join(sorted(data)),
    )
    return ok(serialize_place(place))


@router.post("/{place_id}/archive")
def archive_place(place_id: UUID, db: DbSession, ws: CurrentWorkspace, user: CurrentUser):
    place = _get(db, ws.id, place_id)
    place.archived_at = utcnow()
    place.updated_by = user.id
    _audit_log(
        db, ws=ws, user=user, action="place.archived", target_type="place", target_ids=[place.id]
    )
    return ok(serialize_place(place))


@router.post("/{place_id}/restore")
def restore_place(place_id: UUID, db: DbSession, ws: CurrentWorkspace, user: CurrentUser):
    place = _get(db, ws.id, place_id)
    place.archived_at = None
    place.updated_by = user.id
    _flush_or_conflict(db, place.name)
    _audit_log(
        db, ws=ws, user=user, action="place.restored", target_type="place", target_ids=[place.id]
    )
    return ok(serialize_place(place))
