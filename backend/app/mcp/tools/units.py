"""MCP tools for units — individually tracked boards, devices, modems, SIMs (ADR-0038).

Three reads (`get_unit`, `search_units`, `list_unit_events`) and one write,
`record_unit_event`, which goes through
`domain/units/station.py::record_bench_event` — the same function, kinds,
idempotency and time window as a station's
`POST /api/units/by-code/{code}/events`.

No secrets through MCP, ever: nothing here reads a secret table, and a
`secret_added` event's payload is withheld from `list_unit_events`. A
`station`-scoped token cannot reach this surface at all (`core/deps.py`).
"""

from __future__ import annotations

import datetime
from typing import Any, Literal
from uuid import UUID

from app.domain.parts.models import Part
from app.domain.units import queries as unit_queries
from app.domain.units import service as units
from app.domain.units import station
from app.domain.units.models import Unit, UnitEvent
from app.mcp.principal import Caller
from app.mcp.tools._registry import ToolError, tool
from app.mcp.tools._shared import audit, compact, sid

_WRITE_RATE = "60/minute"
_SEARCH_CAP = 100
_EVENTS_CAP = 500
# Event kinds whose payload never leaves the server through MCP.
_WITHHELD_PAYLOAD_KINDS = frozenset({"secret_added"})


def _tool_error(exc: units.UnitError) -> ToolError:
    return ToolError(f"{exc.code}: {exc.message}")


def _resolve(caller: Caller, unit_id_or_code: str) -> Unit:
    ws_id = caller.ws.id
    try:
        try:
            unit_id = UUID(unit_id_or_code)
        except ValueError:
            return station.unit_by_code(caller.db, workspace_id=ws_id, code=unit_id_or_code)
        return units.get_unit(caller.db, workspace_id=ws_id, unit_id=unit_id)
    except units.UnitError as exc:
        raise _tool_error(exc) from None


def _summary(caller: Caller, unit: Unit, code: str | None) -> dict[str, Any]:
    part = caller.db.get(Part, unit.part_id) if unit.part_id else None
    if part is not None and part.workspace_id != caller.ws.id:
        part = None
    return compact(
        {
            "id": sid(unit.id),
            "code": code,
            "kind": unit.kind,
            "state": unit.state,
            "part_id": sid(unit.part_id),
            "part_name": part.name if part else None,
            "mpn": part.mpn if part else None,
            "hw_revision": unit.hw_revision,
            "fw_version": unit.fw_version,
            "fw_image_sha256": unit.fw_image_sha256,
            "storage_location_id": sid(unit.storage_location_id),
            "place_id": sid(unit.place_id),
            "parent_unit_id": sid(unit.parent_unit_id),
            "note": unit.note,
            "archived": unit.archived_at is not None or None,
        }
    )


def _event(e: UnitEvent) -> dict[str, Any]:
    payload = {"withheld": True} if e.kind in _WITHHELD_PAYLOAD_KINDS else e.payload
    return compact(
        {
            "id": sid(e.id),
            "seq": e.seq,
            "kind": e.kind,
            "payload": payload,
            "occurred_at": e.occurred_at.isoformat(),
            "recorded_at": e.recorded_at.isoformat(),
            "station": e.station,
            "actor_user_id": sid(e.actor_user_id),
            "via_token": e.actor_token_id is not None or None,
        }
    )


@tool()
def get_unit(caller: Caller, unit_id_or_code: str) -> dict[str, Any]:
    """One tracked unit (a board, device, modem or SIM) with what is inside it.

    Args:
        unit_id_or_code: The unit's id, or the code on its label (the
            serial; case and dashes do not matter).

    Returns the unit (`code`, `kind`, `state`, `part_name`/`mpn`,
    `hw_revision`, `fw_version`, `fw_image_sha256`, where it is), its
    `identifiers` (kind + value: mcu_uid, imei, iccid, mac, ...),
    `children` (units installed in it) and `effective_whereabouts`
    (`storage_location_id` or `place_id`, reached through
    `via_parent_unit_ids` when it sits inside another unit).
    Refusal: unit.not_found.
    """
    db, ws_id = caller.db, caller.ws.id
    unit = _resolve(caller, unit_id_or_code)
    children = units.children_of(db, workspace_id=ws_id, unit_id=unit.id)
    codes = units.codes_for(db, workspace_id=ws_id, unit_ids=[unit.id, *(c.id for c in children)])
    where = units.effective_whereabouts(db, workspace_id=ws_id, unit=unit)
    out = _summary(caller, unit, codes.get(unit.id))
    out["identifiers"] = [
        {"kind": i.kind, "value": i.value}
        for i in units.identifiers_for(db, workspace_id=ws_id, unit_id=unit.id)
    ]
    out["children"] = [_summary(caller, c, codes.get(c.id)) for c in children]
    out["effective_whereabouts"] = compact(
        {
            "storage_location_id": sid(where["storage_location_id"]),
            "place_id": sid(where["place_id"]),
            "via_parent_unit_ids": [str(x) for x in where["via_parent_unit_ids"]],
        }
    )
    return out


@tool()
def search_units(
    caller: Caller,
    query: str | None = None,
    state: Literal[
        "received", "assembled", "flashed", "tested", "installed",
        "deployed", "returned", "repair", "scrapped",
    ] | None = None,
    kind: Literal["board", "device", "module", "sim", "other"] | None = None,
    part_id: str | None = None,
    limit: int = 50,
) -> dict[str, Any]:
    """Find tracked units, newest first.

    Args:
        query: Matches a unit's exact code, any identifier value
            (substring: an IMEI, ICCID, MCU uid...), hw_revision, note or
            fw_version.
        state: Only units in this state.
        kind: Only units of this kind.
        part_id: Only units of this part (its id).
        limit: At most this many (1-100, default 50).

    Returns `units` (summaries as in get_unit, without identifiers or
    children) and `truncated` (true when more matched than `limit`).
    """
    cap = max(1, min(limit, _SEARCH_CAP))
    part_uuid = None
    if part_id is not None:
        try:
            part_uuid = UUID(part_id)
        except ValueError:
            raise ToolError("part.not_found: part_id must be a part's id") from None
    rows = unit_queries.search_units(
        caller.db,
        workspace_id=caller.ws.id,
        filters={"state": state, "kind": kind, "part_id": part_uuid},
        q=(query or "").strip() or None,
        limit=cap + 1,
    )
    codes = units.codes_for(caller.db, workspace_id=caller.ws.id, unit_ids=[u.id for u in rows])
    return {
        "units": [_summary(caller, u, codes.get(u.id)) for u in rows[:cap]],
        "truncated": len(rows) > cap,
    }


@tool()
def list_unit_events(
    caller: Caller, unit_id_or_code: str, limit: int = 100
) -> dict[str, Any]:
    """A unit's history: its append-only event log, oldest first.

    Args:
        unit_id_or_code: The unit's id or label code.
        limit: The most recent this many events (1-500, default 100).

    Each event has `seq`, `kind` (created, state_changed, fw_flashed,
    test_result, modification, moved, installed, removed,
    identifier_added, secret_added, note), `payload`, `occurred_at`,
    `recorded_at`, `station` and who recorded it. The payload of a
    secret_added event is withheld. `truncated` is true when older
    events were left out.
    """
    unit = _resolve(caller, unit_id_or_code)
    cap = max(1, min(limit, _EVENTS_CAP))
    events = units.list_events(caller.db, workspace_id=caller.ws.id, unit_id=unit.id)
    return {
        "unit_id": sid(unit.id),
        "events": [_event(e) for e in events[-cap:]],
        "truncated": len(events) > cap,
    }


@tool(writes=True, rate=_WRITE_RATE)
def record_unit_event(
    caller: Caller,
    unit_id_or_code: str,
    kind: Literal["fw_flashed", "test_result", "state_changed", "identifier_added", "note"],
    payload: dict[str, Any],
    idempotency_key: str,
    occurred_at: str | None = None,
    station_name: str | None = None,
    comment: str | None = None,
) -> dict[str, Any]:
    """Append one event to a unit's history (firmware, test, state, identifier, note).

    Payload by kind:
    - fw_flashed: {fw_version (required), fw_image_sha256 (64 hex),
      tool, result: "ok" | "fail" (default ok)}. A failed flash is
      recorded but leaves the unit's current firmware unchanged.
    - test_result: {result: "pass" | "fail", name (required), summary,
      attachment_id (an attachment already on this unit)}.
    - state_changed: {to: received | assembled | flashed | tested |
      installed | deployed | returned | repair | scrapped}.
    - identifier_added: {kind: mcu_uid | imei | iccid | imsi | msisdn |
      mac | eui64 | vendor_serial | other, value}.
    - note: {text}.
    Moving, installing and removing units is done in the app, not here.

    Args:
        unit_id_or_code: The unit's id or label code.
        kind: One of the five kinds above.
        payload: The fields for that kind.
        idempotency_key: Your unique key for THIS event (e.g. a run id).
            Retrying with the same key returns the first event and writes
            nothing — always retry with the same key.
        occurred_at: ISO-8601 with offset, when it happened; at most 7
            days ago and 5 minutes ahead. Default: now.
        station_name: Which bench or agent recorded it.
        comment: Free text stored with the event.

    Refusals (nothing written): unit.not_found, unit.invalid (bad
    payload, kind or time), unit.conflict (key already used for another
    event), unit.identifier_taken, attachment.not_found,
    auth.token_read_only.

    Returns `event` and `replayed` (true when the key was already used).
    """
    if not idempotency_key or len(idempotency_key) > 200:
        raise ToolError("unit.invalid: idempotency_key must be 1-200 characters")
    unit = _resolve(caller, unit_id_or_code)
    when = None
    if occurred_at is not None:
        try:
            when = datetime.datetime.fromisoformat(occurred_at)
        except ValueError:
            raise ToolError("unit.invalid: occurred_at must be ISO-8601") from None
    body = dict(payload or {})
    if comment:
        body["comment"] = comment[:2000]
    try:
        event, replayed = station.record_bench_event(
            caller.db,
            workspace_id=caller.ws.id,
            unit=unit,
            kind=kind,
            payload=body,
            actor=units.Actor(
                user_id=caller.user.id,
                token_id=caller.token.id,
                station=(station_name or None) and station_name[:100],
            ),
            idempotency_key=idempotency_key,
            occurred_at=when,
        )
    except units.UnitError as exc:
        raise _tool_error(exc) from None
    if not replayed:
        audit(
            caller,
            action="unit.event_recorded",
            target_type="unit",
            target_id=unit.id,
            comment=f"kind={kind}",
        )
    return {"event": _event(event), "replayed": replayed}
