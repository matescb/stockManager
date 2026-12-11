"""/api/lots/{lot_id}/units — label the boards of a lot (ADR-0038 intake).

Thin wrapper over ``domain/units/intake.py``. The intake writes no ledger
row; every unit it creates goes through ``units.service.create_unit`` and
so through ``record_event``. One audit row per request that created
anything, naming the units and the count — never the codes.
"""

from __future__ import annotations

from typing import Any, NoReturn
from uuid import UUID

from fastapi import APIRouter, Request, status

from app.api.routes.units import serialize_unit
from app.core.deps import CurrentUser, CurrentWorkspace, DbSession
from app.core.errors import raise_http
from app.core.responses import ok
from app.domain._quantity import quantity_out
from app.domain.audit.service import log as _audit_log
from app.domain.units import intake
from app.domain.units import service as units
from app.domain.units.models import Unit
from app.domain.units.schemas import LotUnitsIn

router = APIRouter()


def _raise(exc: units.UnitError) -> NoReturn:
    raise_http(exc.status, exc.code, exc.message, **exc.extra)


def _summary(cap: units.LotCapacity) -> dict[str, Any]:
    return {
        "on_hand": quantity_out(cap.on_hand),
        "units_in_stock": cap.units_in_stock,
        "units_total": cap.units_total,
        "available": cap.available,
    }


def _serialize_all(db, ws_id: UUID, rows: list[Unit]) -> list[dict[str, Any]]:
    codes = units.codes_for(db, workspace_id=ws_id, unit_ids=[u.id for u in rows])
    return [serialize_unit(u, codes.get(u.id)) for u in rows]


@router.get("/{lot_id}/units")
def list_lot_units(lot_id: UUID, db: DbSession, ws: CurrentWorkspace):
    """The lot's units and the running count the Label-boards dialog shows."""
    try:
        lot = intake.get_lot(db, workspace_id=ws.id, lot_id=lot_id)
        cap = units.lot_capacity(db, workspace_id=ws.id, lot=lot)
    except units.UnitError as exc:
        _raise(exc)
    rows = intake.lot_units(db, workspace_id=ws.id, lot_id=lot.id)
    return ok(
        {"lot_id": str(lot.id), "summary": _summary(cap), "units": _serialize_all(db, ws.id, rows)}
    )


@router.post("/{lot_id}/units", status_code=status.HTTP_201_CREATED)
def individualise_lot(
    lot_id: UUID,
    payload: LotUnitsIn,
    request: Request,
    db: DbSession,
    ws: CurrentWorkspace,
    user: CurrentUser,
):
    token = getattr(request.state, "api_token", None)
    actor = units.Actor(
        user_id=user.id, token_id=getattr(token, "id", None), station=payload.station
    )
    try:
        result = intake.individualise_lot(
            db, ws=ws, lot_id=lot_id, data=payload, actor=actor
        )
    except units.UnitError as exc:
        _raise(exc)
    if result.created:
        _audit_log(
            db,
            ws=ws,
            user=user,
            action="unit.intake",
            target_type="unit",
            target_ids=[u.id for u in result.created],
            comment=f"lot={result.lot.id} count={len(result.created)} kind={payload.kind}",
        )
    return ok(
        {
            "lot_id": str(result.lot.id),
            "created": _serialize_all(db, ws.id, result.created),
            "existing": _serialize_all(db, ws.id, result.existing),
            "summary": _summary(result.capacity),
        }
    )
