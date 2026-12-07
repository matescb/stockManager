"""Several SPICE models per part — REST (SM-020 part 2).

Mounted under `/api/parts` beside `eda.parts_router`:

* `PUT /{part_id}/spice-models/{datafile_id}` — attach a SPICE model, or
  re-describe one already attached (`origin`, `dc_v`, `temp_c`, `note`).
  Works on the default model too, which is how it gets an origin.
* `DELETE /{part_id}/spice-models/{datafile_id}` — detach. The default
  model (`part_eda.spice_datafile_id`) stays the default; only its
  description row goes.

The list is read on `GET /api/parts/{id}/eda` as `spice_models` (and MCP
`get_part_eda`). Logic in `domain/eda/spice_models.py`.
"""
from __future__ import annotations

from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Request
from pydantic import BaseModel, ConfigDict, Field

from app.api.routes._eda_shared import audit as _audit
from app.api.routes._parts_shared import get_part as _get_part
from app.core.deps import CurrentUser, CurrentWorkspace, DbSession
from app.core.ratelimit import limiter, workspace_key
from app.core.responses import Envelope, ok
from app.domain.eda import service as eda_service
from app.domain.eda import spice_models

parts_router = APIRouter()

_RATE = "60/minute"


class SpiceModelIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    origin: Literal["vendor", "murata_mirror", "converted", "user"] | None = None
    dc_v: float | None = Field(default=None, description="DC bias the model describes, volts")
    temp_c: float | None = Field(default=None, description="Temperature, °C")
    note: str | None = Field(default=None, max_length=2000)


def _models(db, ws, part) -> list[dict]:
    config = eda_service.get_part_eda(db, ws=ws, part=part)
    return spice_models.spice_models_payload(db, ws=ws, part_id=part.id, config=config)


@parts_router.put("/{part_id}/spice-models/{datafile_id}")
@limiter.limit(_RATE, key_func=workspace_key)
def put_spice_model(
    request: Request,
    part_id: UUID,
    datafile_id: UUID,
    payload: SpiceModelIn,
    db: DbSession,
    ws: CurrentWorkspace,
    user: CurrentUser,
) -> Envelope[dict]:
    """Attach or re-describe; answers the part's whole `spice_models` list."""
    part = _get_part(db, ws.id, part_id)
    _row, created = spice_models.attach(
        db,
        ws=ws,
        part=part,
        datafile_id=datafile_id,
        origin=payload.origin,
        dc_v=payload.dc_v,
        temp_c=payload.temp_c,
        note=payload.note,
        user_id=user.id,
    )
    _audit(
        request, db, ws, user,
        action="part_spice_model.attached" if created else "part_spice_model.updated",
        target_type="part",
        target_id=part.id,
        comment=f"datafile={datafile_id} origin={payload.origin}",
    )
    return ok({"spice_models": _models(db, ws, part)})


@parts_router.delete("/{part_id}/spice-models/{datafile_id}")
@limiter.limit(_RATE, key_func=workspace_key)
def delete_spice_model(
    request: Request,
    part_id: UUID,
    datafile_id: UUID,
    db: DbSession,
    ws: CurrentWorkspace,
    user: CurrentUser,
) -> Envelope[dict]:
    part = _get_part(db, ws.id, part_id)
    spice_models.detach(db, ws=ws, part=part, datafile_id=datafile_id)
    _audit(
        request, db, ws, user,
        action="part_spice_model.detached",
        target_type="part",
        target_id=part.id,
        comment=f"datafile={datafile_id}",
    )
    return ok({"spice_models": _models(db, ws, part)})
