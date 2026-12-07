"""MCP tools for several SPICE models per part (SM-020 part 2).

`attach_spice_model` attaches a SPICE file already uploaded to this
workspace (`upload_eda_asset` kind "spice") to a part, with its origin and
operating point, or re-describes one already attached — including the
part's default model, which is how an existing model gets an origin.
`detach_spice_model` removes one. The list itself is read with
`get_part_eda` → `spice_models`. Logic in `domain/eda/spice_models.py`.
"""
from __future__ import annotations

from typing import Any, Literal
from uuid import UUID

from app.core.errors import ErrorCodes
from app.domain.eda import service as eda_service
from app.domain.eda import spice_models
from app.mcp.principal import Caller
from app.mcp.tools._registry import ToolError, tool
from app.mcp.tools._shared import audit, resolve_part

_RATE = "60/minute"  # same ceiling as set_part_eda


def _uuid(value: str) -> UUID:
    try:
        return UUID(str(value))
    except ValueError:
        raise ToolError(
            ErrorCodes.EDA_DATAFILE_NOT_FOUND, f"{value!r} is not a data file id"
        ) from None


def _listing(caller: Caller, part) -> list[dict[str, Any]]:
    config = eda_service.get_part_eda(caller.db, ws=caller.ws, part=part)
    return spice_models.spice_models_payload(
        caller.db, ws=caller.ws, part_id=part.id, config=config
    )


@tool(writes=True, rate=_RATE)
def attach_spice_model(
    caller: Caller,
    part_id_or_mpn: str,
    datafile_id: str,
    origin: Literal["vendor", "murata_mirror", "converted", "user"] | None = None,
    dc_v: float | None = None,
    temp_c: float | None = None,
    note: str | None = None,
) -> dict[str, Any]:
    """Attach a SPICE model to a part, with where it came from and its operating point.

    A part can hold several models — e.g. one Murata capacitor file per DC
    bias and temperature. The part's DEFAULT model (the one the KiCad
    simulation uses, set with set_part_eda / upload_eda_asset) is not
    changed; calling this with the default model's id records its origin.
    Calling it again for the same file replaces the description (an
    omitted argument is written as null).

    Args:
        part_id_or_mpn: The part's id or exact MPN.
        datafile_id: A SPICE data file id in this workspace (from
            upload_eda_asset kind "spice", or get_part_eda).
        origin: vendor (manufacturer's model), murata_mirror (from the
            owner's Murata mirror), converted (translated from another
            format), user (written by hand). Null when unknown.
        dc_v: DC bias the model describes, volts. Null when the model is
            not specific to a bias.
        temp_c: Temperature the model describes, °C. Null when not
            specific.
        note: Free text, at most 2000 characters.

    Returns `spice_models`: every model of the part — default first —
    each `{datafile_id, name, sha256, origin, conditions: {dc_v, temp_c},
    note, is_default, archived, file_url}`.
    """
    part = resolve_part(caller, part_id_or_mpn)
    _row, created = spice_models.attach(
        caller.db,
        ws=caller.ws,
        part=part,
        datafile_id=_uuid(datafile_id),
        origin=origin,
        dc_v=dc_v,
        temp_c=temp_c,
        note=note,
        user_id=caller.user.id,
    )
    audit(
        caller,
        action="part_spice_model.attached" if created else "part_spice_model.updated",
        target_type="part",
        target_id=part.id,
        comment=f"datafile={datafile_id} origin={origin}",
    )
    return {"part_id": str(part.id), "created": created, "spice_models": _listing(caller, part)}


@tool(writes=True, rate=_RATE)
def detach_spice_model(caller: Caller, part_id_or_mpn: str, datafile_id: str) -> dict[str, Any]:
    """Detach a SPICE model from a part (the file itself stays in the library).

    Detaching the default model's entry only drops its description
    (origin, conditions, note); it stays the part's default. Use
    set_part_eda to change the default.

    Args:
        part_id_or_mpn: The part's id or exact MPN.
        datafile_id: The attached model's data file id.

    Returns the remaining `spice_models`.
    """
    part = resolve_part(caller, part_id_or_mpn)
    spice_models.detach(caller.db, ws=caller.ws, part=part, datafile_id=_uuid(datafile_id))
    audit(
        caller,
        action="part_spice_model.detached",
        target_type="part",
        target_id=part.id,
        comment=f"datafile={datafile_id}",
    )
    return {"part_id": str(part.id), "spice_models": _listing(caller, part)}
