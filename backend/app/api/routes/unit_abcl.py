"""/api/units/{id}/abcl — the as-built configuration list (ADR-0038).

Reads: the live ABCL (``?format=csv|json`` downloads a file instead of
the envelope), the frozen snapshots, and a diff between two snapshots or
a snapshot and the live tree. The one write, ``POST …/abcl/snapshots``,
freezes the live list and logs one audit row. Everything is built by
``domain/units/abcl.py``.
"""

from __future__ import annotations

import json
from typing import Any, Literal, NoReturn
from uuid import UUID

from fastapi import APIRouter, Query, Response, status
from pydantic import BaseModel, ConfigDict, Field

from app.core.deps import CurrentUser, CurrentWorkspace, DbSession
from app.core.errors import ErrorCodes, raise_http
from app.core.responses import ok
from app.domain.audit.service import log as _audit_log
from app.domain.codes import service as codes_service
from app.domain.units import abcl as abcl_service
from app.domain.units import service as units
from app.domain.units.models import Unit, UnitAbclSnapshot

router = APIRouter()

DownloadFormat = Literal["csv", "json"]


class SnapshotIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: str | None = Field(default=None, max_length=500)


def _raise(exc: units.UnitError) -> NoReturn:
    raise_http(exc.status, exc.code, exc.message, **exc.extra)


def _get(db, ws_id: UUID, unit_id: UUID) -> Unit:
    try:
        return units.get_unit(db, workspace_id=ws_id, unit_id=unit_id)
    except units.UnitError as exc:
        _raise(exc)


def _snapshot(db, ws_id: UUID, unit_id: UUID, version: int) -> UnitAbclSnapshot:
    try:
        return abcl_service.get_snapshot(db, workspace_id=ws_id, unit_id=unit_id, version=version)
    except units.UnitError as exc:
        _raise(exc)


def _filename(document: dict[str, Any], suffix: str, ext: str) -> str:
    serial = document.get("header", {}).get("serial") or "unit"
    safe = "".join(c for c in serial if c.isalnum()) or "unit"
    return f"abcl-{safe}{suffix}.{ext}"


def _respond(document: dict[str, Any], fmt: DownloadFormat | None, suffix: str = ""):
    """The envelope, or a file download when ``format`` is given."""
    if fmt is None:
        return ok(document)
    if fmt == "csv":
        body, media = abcl_service.to_csv(document), "text/csv; charset=utf-8"
    else:
        body = json.dumps(document, indent=2, sort_keys=False)
        media = "application/json"
    name = _filename(document, suffix, fmt)
    return Response(
        content=body,
        media_type=media,
        headers={"Content-Disposition": f'attachment; filename="{name}"'},
    )


def _serialize_snapshot(row: UnitAbclSnapshot, *, with_content: bool) -> dict[str, Any]:
    out = {
        "id": str(row.id),
        "unit_id": str(row.unit_id),
        "version": row.version,
        "reason": row.reason,
        "created_at": row.created_at.isoformat(),
        "created_by": str(row.created_by) if row.created_by else None,
        "item_count": len((row.content or {}).get("items", [])),
    }
    if with_content:
        out["content"] = row.content
    return out


@router.get("/by-code/{code}/abcl")
def get_abcl_by_code(
    code: str,
    db: DbSession,
    ws: CurrentWorkspace,
    user: CurrentUser,
    format: DownloadFormat | None = Query(default=None),  # noqa: A002
):
    row = codes_service.resolve(db, ws=ws, code=code)
    if row.entity_type != "unit":
        raise_http(status.HTTP_404_NOT_FOUND, ErrorCodes.UNIT_NOT_FOUND, "unit not found")
    unit = _get(db, ws.id, row.entity_id)
    return _respond(
        abcl_service.build(db, workspace_id=ws.id, unit=unit, generated_by=user), format
    )


@router.get("/{unit_id}/abcl")
def get_abcl(
    unit_id: UUID,
    db: DbSession,
    ws: CurrentWorkspace,
    user: CurrentUser,
    format: DownloadFormat | None = Query(default=None),  # noqa: A002
):
    unit = _get(db, ws.id, unit_id)
    return _respond(
        abcl_service.build(db, workspace_id=ws.id, unit=unit, generated_by=user), format
    )


@router.get("/{unit_id}/abcl/snapshots")
def list_abcl_snapshots(unit_id: UUID, db: DbSession, ws: CurrentWorkspace):
    unit = _get(db, ws.id, unit_id)
    rows = abcl_service.list_snapshots(db, workspace_id=ws.id, unit_id=unit.id)
    return ok([_serialize_snapshot(r, with_content=False) for r in rows])


@router.post("/{unit_id}/abcl/snapshots", status_code=status.HTTP_201_CREATED)
def take_abcl_snapshot(
    unit_id: UUID, payload: SnapshotIn, db: DbSession, ws: CurrentWorkspace, user: CurrentUser
):
    unit = _get(db, ws.id, unit_id)
    row = abcl_service.take_snapshot(
        db, workspace_id=ws.id, unit=unit, reason=payload.reason, user=user
    )
    _audit_log(
        db,
        ws=ws,
        user=user,
        action="unit.abcl_snapshot_taken",
        target_type="unit",
        target_ids=[unit.id],
        comment=f"version={row.version}",
    )
    return ok(_serialize_snapshot(row, with_content=True))


@router.get("/{unit_id}/abcl/snapshots/{version}")
def get_abcl_snapshot(
    unit_id: UUID,
    version: int,
    db: DbSession,
    ws: CurrentWorkspace,
    format: DownloadFormat | None = Query(default=None),  # noqa: A002
):
    unit = _get(db, ws.id, unit_id)
    row = _snapshot(db, ws.id, unit.id, version)
    if format is not None:
        return _respond(row.content, format, suffix=f"-v{row.version}")
    return ok(_serialize_snapshot(row, with_content=True))


def _side(db, ws, user, unit: Unit, ref: str) -> tuple[dict[str, Any], dict[str, Any]]:
    """(descriptor, document) for ``ref`` = a snapshot version or ``live``."""
    if ref == "live":
        document = abcl_service.build(db, workspace_id=ws.id, unit=unit, generated_by=user)
        return {"live": True, "version": None}, document
    try:
        version = int(ref)
    except ValueError:
        raise_http(
            422,
            ErrorCodes.UNIT_INVALID,
            "from/to must be a snapshot version or 'live'",
        )
    row = _snapshot(db, ws.id, unit.id, version)
    descriptor = {
        "live": False,
        "version": row.version,
        "created_at": row.created_at.isoformat(),
        "reason": row.reason,
    }
    return descriptor, row.content


@router.get("/{unit_id}/abcl/diff")
def diff_abcl(
    unit_id: UUID,
    db: DbSession,
    ws: CurrentWorkspace,
    user: CurrentUser,
    from_ref: str = Query(alias="from", max_length=20),
    to_ref: str = Query(default="live", alias="to", max_length=20),
):
    unit = _get(db, ws.id, unit_id)
    old_desc, old = _side(db, ws, user, unit, from_ref)
    new_desc, new = _side(db, ws, user, unit, to_ref)
    return ok({"from": old_desc, "to": new_desc, **abcl_service.diff(old, new)})
