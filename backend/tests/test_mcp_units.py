"""MCP unit tools (ADR-0038): get_unit, search_units, list_unit_events,
record_unit_event — and the station token's refusal on /mcp.

Harness (server lifespan, client, call helpers) comes from test_mcp.py.
"""

from __future__ import annotations

from uuid import UUID

from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.domain.audit.models import AuditLog
from app.domain.units import service as units_service
from app.domain.units.models import Unit, UnitEvent
from app.main import app
from app.mcp.tools import load_tools
from tests._factories import create_part, signup_user
from tests.test_mcp import _mint, call, call_error, mcp_session, refuses_the_credential


def _unit(client, **extra) -> dict:
    part_id = create_part(client, "MCP unit board")
    r = client.post("/api/units", json={"part_id": part_id, "kind": "device", **extra})
    assert r.status_code == 201, r.text
    return r.json()["data"]


async def test_station_token_is_refused_on_mcp(authed_client):
    token = _mint(authed_client, scope="station")["token"]
    async with refuses_the_credential():
        async with mcp_session(token) as s:
            await s.list_tools()


def test_no_mcp_tool_touches_secrets():
    names = {spec.name for spec in load_tools()}
    assert not [n for n in names if "secret" in n]


async def test_get_search_and_history(authed_client, db):
    unit = _unit(authed_client, hw_revision="B2")
    child = _unit(authed_client)
    r = authed_client.post(
        f"/api/units/{unit['id']}/identifiers", json={"kind": "imei", "value": "490154203237518"}
    )
    assert r.status_code == 201, r.text
    r = authed_client.post(f"/api/units/{unit['id']}/install", json={"child_unit_id": child["id"]})
    assert r.status_code == 200, r.text
    # A secret_added event (written by the secrets builder's endpoint in the
    # real flow) must never show its payload here.
    row = db.get(Unit, UUID(unit["id"]))
    units_service.record_event(
        db,
        workspace_id=row.workspace_id,
        unit=row,
        kind="secret_added",
        payload={"ciphertext": "age-encryption.org/v1 SECRETBLOB"},
        actor=units_service.Actor(user_id=None),
    )
    db.flush()
    token = _mint(authed_client)["token"]
    async with mcp_session(token) as s:
        got = await call(s, "get_unit", unit_id_or_code=unit["code"].lower())
        assert got["id"] == unit["id"]
        assert got["identifiers"] == [{"kind": "imei", "value": "490154203237518"}]
        assert [c["id"] for c in got["children"]] == [child["id"]]
        by_id = await call(s, "get_unit", unit_id_or_code=child["id"])
        assert by_id["effective_whereabouts"]["via_parent_unit_ids"] == [unit["id"]]

        found = await call(s, "search_units", query="20323")
        assert [u["id"] for u in found["units"]] == [unit["id"]]
        assert found["truncated"] is False
        assert (await call(s, "search_units", kind="device", limit=1))["truncated"] is True

        history = await call(s, "list_unit_events", unit_id_or_code=unit["code"])
        kinds = [e["kind"] for e in history["events"]]
        assert kinds == ["created", "identifier_added", "secret_added"]
        assert history["events"][-1]["payload"] == {"withheld": True}
        assert "SECRETBLOB" not in str(history)


async def test_record_unit_event_is_idempotent_and_audited(authed_client, db):
    unit = _unit(authed_client)
    token = _mint(authed_client)["token"]
    args = {
        "unit_id_or_code": unit["code"],
        "kind": "fw_flashed",
        "payload": {"fw_version": "3.0.1", "fw_image_sha256": "cd" * 32, "tool": "west"},
        "idempotency_key": "agent-run-42",
        "station_name": "ci-agent",
    }
    async with mcp_session(token) as s:
        first = await call(s, "record_unit_event", **args)
        again = await call(s, "record_unit_event", **args)
    assert first["replayed"] is False and again["replayed"] is True
    assert first["event"]["id"] == again["event"]["id"]
    events = db.execute(
        select(UnitEvent).where(
            UnitEvent.unit_id == UUID(unit["id"]), UnitEvent.kind == "fw_flashed"
        )
    ).scalars().all()
    assert len(events) == 1 and events[0].station == "ci-agent"
    assert events[0].actor_token_id is not None
    db.expire_all()
    assert db.get(Unit, UUID(unit["id"])).fw_version == "3.0.1"
    assert db.execute(
        select(func.count()).select_from(AuditLog).where(
            AuditLog.action == "unit.event_recorded"
        )
    ).scalar_one() == 1


async def test_record_unit_event_validates_like_the_rest_route(authed_client):
    unit = _unit(authed_client)
    token = _mint(authed_client)["token"]
    base = {"unit_id_or_code": unit["code"], "idempotency_key": "k"}
    async with mcp_session(token) as s:
        err = await call_error(
            s, "record_unit_event", kind="test_result", payload={"result": "meh"}, **base
        )
        assert "unit.invalid" in err
        err = await call_error(
            s, "record_unit_event", kind="note", payload={},
            occurred_at="2001-01-01T00:00:00+00:00", **base,
        )
        assert "unit.invalid" in err
        err = await call_error(
            s, "record_unit_event", kind="note", payload={},
            unit_id_or_code="ZZZZZZZZ", idempotency_key="k",
        )
        assert "unit.not_found" in err


async def test_read_only_token_cannot_record(authed_client):
    unit = _unit(authed_client)
    token = _mint(authed_client, read_only=True)["token"]
    async with mcp_session(token) as s:
        assert (await call(s, "get_unit", unit_id_or_code=unit["code"]))["id"] == unit["id"]
        err = await call_error(
            s, "record_unit_event", unit_id_or_code=unit["code"], kind="note",
            payload={}, idempotency_key="ro",
        )
    assert "auth.token_read_only" in err


async def test_other_workspace_sees_no_units(authed_client, db):
    unit = _unit(authed_client)
    outsider = TestClient(app)
    signup_user(outsider)
    token = _mint(outsider)["token"]
    async with mcp_session(token) as s:
        assert "unit.not_found" in await call_error(
            s, "get_unit", unit_id_or_code=unit["code"]
        )
        assert "unit.not_found" in await call_error(
            s, "get_unit", unit_id_or_code=unit["id"]
        )
        assert (await call(s, "search_units", query=unit["code"]))["units"] == []
        assert "unit.not_found" in await call_error(
            s, "list_unit_events", unit_id_or_code=unit["code"]
        )
        assert "unit.not_found" in await call_error(
            s, "record_unit_event", unit_id_or_code=unit["code"], kind="note",
            payload={}, idempotency_key="x",
        )
    count = db.execute(
        select(func.count()).select_from(UnitEvent).where(UnitEvent.unit_id == UUID(unit["id"]))
    ).scalar_one()
    assert count == 1
