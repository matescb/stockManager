"""Several SPICE models per part, with origin and conditions (SM-020 part 2).

`part_eda.spice_datafile_id` stays the part's DEFAULT model — the one the
KiCad sim binding uses — and nothing here changes it. `part_spice_models`
adds any number of further models (a Murata capacitor ships one file per
DC bias and temperature) and describes each: `origin` (vendor,
murata_mirror, converted, user), the operating point (`dc_v`, `temp_c`)
and a `note`. A row may describe the default model too; that is how an
existing model gets its origin.

Read: `spice_models_payload` — the default model first (even with no row,
then `origin` null), then the rest by bias and temperature. Both REST
`GET /api/parts/{id}/eda` and MCP `get_part_eda` report it.

Write: `attach` (upsert by part + file) and `detach`. Attaching to a part
that has no EDA configuration creates an empty one, so the model is
visible on the part's EDA record; it sets no default.

Workspace isolation: every query filters on `ws.id`; the file is resolved
through `service.get_entry`, which is workspace-scoped, and the 0091
trigger checks both FKs again in the database.
"""
from __future__ import annotations

from decimal import Decimal, InvalidOperation
from typing import Any
from urllib.parse import quote
from uuid import UUID

from fastapi import status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.errors import ErrorCodes, raise_http
from app.domain.eda import service as eda_service
from app.domain.eda import storage
from app.domain.eda.models import (
    SPICE_MODEL_ORIGINS,
    EdaDatafile,
    PartEda,
    PartSpiceModel,
)

__all__ = ["attach", "detach", "spice_models_payload"]

_NOTE_MAX = 2000
_DC_V_LIMIT = Decimal("10000")
_TEMP_RANGE = (Decimal("-273.15"), Decimal("1000"))


def _invalid(message: str) -> None:
    raise_http(
        status.HTTP_422_UNPROCESSABLE_CONTENT,
        code=ErrorCodes.EDA_SPICE_MODEL_INVALID,
        message=message,
    )


def _decimal(value: Any, field: str) -> Decimal | None:
    if value is None or value == "":
        return None
    try:
        out = Decimal(str(value))
    except (InvalidOperation, ValueError):
        _invalid(f"{field} must be a number")
    if not out.is_finite():
        _invalid(f"{field} must be a finite number")
    return out


def _file_url(ws_id: UUID, datafile: EdaDatafile) -> str:
    ext = storage.EXT_BY_KIND[datafile.kind]
    return (
        f"/api/eda/files/{ws_id}/{datafile.sha256}.{ext}"
        f"?name={quote((datafile.name or 'model')[:100])}"
    )


def _num(value: Decimal | None) -> float | None:
    return float(value) if value is not None else None


def spice_models_payload(
    db: Session, *, ws: Any, part_id: UUID, config: PartEda | None
) -> list[dict[str, Any]]:
    """The part's SPICE models: default first, then by (dc_v, temp_c, name)."""
    rows = db.execute(
        select(PartSpiceModel, EdaDatafile)
        .join(EdaDatafile, EdaDatafile.id == PartSpiceModel.datafile_id)
        .where(PartSpiceModel.workspace_id == ws.id)
        .where(PartSpiceModel.part_id == part_id)
        .where(EdaDatafile.workspace_id == ws.id)
    ).all()
    default_id = config.spice_datafile_id if config is not None else None
    out: list[dict[str, Any]] = []
    seen: set[UUID] = set()
    for row, datafile in rows:
        seen.add(datafile.id)
        out.append(_entry(ws, datafile, row, is_default=datafile.id == default_id))
    if default_id is not None and default_id not in seen:
        datafile = db.execute(
            select(EdaDatafile)
            .where(EdaDatafile.workspace_id == ws.id)
            .where(EdaDatafile.id == default_id)
        ).scalars().first()
        if datafile is not None:
            out.append(_entry(ws, datafile, None, is_default=True))

    def order(e: dict[str, Any]):
        c = e["conditions"]
        return (
            not e["is_default"],
            c["dc_v"] is None, c["dc_v"] or 0.0,
            c["temp_c"] is None, c["temp_c"] or 0.0,
            e["name"] or "",
        )

    return sorted(out, key=order)


def _entry(ws, datafile: EdaDatafile, row: PartSpiceModel | None, *, is_default: bool):
    return {
        "datafile_id": str(datafile.id),
        "name": datafile.name,
        "sha256": datafile.sha256,
        "origin": row.origin if row is not None else None,
        "conditions": {
            "dc_v": _num(row.dc_v) if row is not None else None,
            "temp_c": _num(row.temp_c) if row is not None else None,
        },
        "note": row.note if row is not None else None,
        "is_default": is_default,
        "archived": datafile.archived_at is not None,
        "file_url": _file_url(ws.id, datafile),
    }


def attach(
    db: Session,
    *,
    ws: Any,
    part,
    datafile_id: UUID,
    origin: str | None,
    dc_v: Any = None,
    temp_c: Any = None,
    note: str | None = None,
    user_id: UUID | None,
) -> tuple[PartSpiceModel, bool]:
    """Attach (or re-describe) one SPICE model; `(row, created)`.

    A full replacement of the row's description: an omitted `dc_v` /
    `temp_c` / `note` / `origin` is written as null.
    """
    if origin is not None and origin not in SPICE_MODEL_ORIGINS:
        _invalid(f"origin must be one of {', '.join(SPICE_MODEL_ORIGINS)}")
    dc = _decimal(dc_v, "dc_v")
    temp = _decimal(temp_c, "temp_c")
    if dc is not None and abs(dc) > _DC_V_LIMIT:
        _invalid("dc_v is out of range")
    if temp is not None and not (_TEMP_RANGE[0] <= temp <= _TEMP_RANGE[1]):
        _invalid("temp_c is out of range")
    note = (note or "").strip() or None
    if note is not None and len(note) > _NOTE_MAX:
        _invalid(f"note is longer than {_NOTE_MAX} characters")

    datafile = eda_service.get_entry(db, ws=ws, Model=EdaDatafile, entry_id=datafile_id)
    if datafile.kind != "spice":
        raise_http(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            code=ErrorCodes.EDA_UNSUPPORTED_KIND,
            message=f'"{datafile.name}" is a {datafile.kind} file, not a SPICE model',
        )
    if datafile.archived_at is not None:
        raise_http(
            status.HTTP_409_CONFLICT,
            code=ErrorCodes.EDA_ARCHIVED,
            message=f'data file "{datafile.name}" is archived',
            existing_id=str(datafile.id),
        )

    if eda_service.get_part_eda(db, ws=ws, part=part) is None:
        db.add(PartEda(workspace_id=ws.id, part_id=part.id, created_by=user_id))
        db.flush()

    row = db.execute(
        select(PartSpiceModel)
        .where(PartSpiceModel.workspace_id == ws.id)
        .where(PartSpiceModel.part_id == part.id)
        .where(PartSpiceModel.datafile_id == datafile.id)
    ).scalars().first()
    created = row is None
    if created:
        row = PartSpiceModel(
            workspace_id=ws.id, part_id=part.id, datafile_id=datafile.id, created_by=user_id
        )
        db.add(row)
    row.origin = origin
    row.dc_v = dc
    row.temp_c = temp
    row.note = note
    db.flush()
    return row, created


def detach(db: Session, *, ws: Any, part, datafile_id: UUID) -> None:
    """Remove the description row. The default model itself stays the default
    (`part_eda.spice_datafile_id` is not touched); only its origin goes."""
    row = db.execute(
        select(PartSpiceModel)
        .where(PartSpiceModel.workspace_id == ws.id)
        .where(PartSpiceModel.part_id == part.id)
        .where(PartSpiceModel.datafile_id == datafile_id)
    ).scalars().first()
    if row is None:
        raise_http(
            status.HTTP_404_NOT_FOUND,
            code=ErrorCodes.EDA_SPICE_MODEL_NOT_ATTACHED,
            message="that SPICE model is not attached to this part",
        )
    db.delete(row)
    db.flush()
