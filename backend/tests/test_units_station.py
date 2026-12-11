"""Station tokens and bench events (ADR-0038).

A ``station`` token may read a unit by code and post bench events on it,
and nothing else; bench events are idempotent, time-bounded and validated
the same way through every door.
"""

from __future__ import annotations

import datetime
from uuid import UUID

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.domain.audit.models import AuditLog
from app.domain.units import service as units_service
from app.domain.units.models import Unit, UnitEvent, UnitIdentifier
from app.main import app
from tests._factories import signup_user

PDF = b"%PDF-1.4\n%test report\n"
SHA = "ab" * 32


def _part(client, name="Bench board") -> str:
    r = client.post("/api/parts", json={"name": name, "part_type": "local"})
    assert r.status_code == 201, r.text
    return r.json()["data"]["id"]


def _unit(client, **extra) -> dict:
    r = client.post(
        "/api/units", json={"part_id": _part(client), "kind": "board", **extra}
    )
    assert r.status_code == 201, r.text
    return r.json()["data"]


def _mint(client, **body) -> str:
    body.setdefault("label", "flash-bench-1")
    r = client.post("/api/tokens", json=body)
    assert r.status_code == 201, r.text
    return r.json()["data"]["token"]


def _bench(token: str) -> TestClient:
    """A cookieless client that authenticates only with ``token``."""
    return TestClient(app, headers={"Authorization": f"Token {token}"})


def _now() -> str:
    return datetime.datetime.now(datetime.UTC).isoformat()


@pytest.fixture
def station(authed_client) -> TestClient:
    return _bench(_mint(authed_client, scope="station"))


def _events(db, unit_id: str, kind: str | None = None) -> list[UnitEvent]:
    stmt = select(UnitEvent).where(UnitEvent.unit_id == UUID(unit_id))
    if kind:
        stmt = stmt.where(UnitEvent.kind == kind)
    return list(db.execute(stmt.order_by(UnitEvent.seq)).scalars())


def _cache_matches_log(db, unit_id: str) -> None:
    unit = db.get(Unit, UUID(unit_id))
    db.refresh(unit)
    replay = units_service.replay(db, workspace_id=unit.workspace_id, unit_id=unit.id)
    assert units_service.cache_of(unit) == replay


# --- minting ---------------------------------------------------------------------


def test_station_token_mints_with_its_scope(authed_client):
    r = authed_client.post("/api/tokens", json={"label": "bench", "scope": "station"})
    assert r.status_code == 201, r.text
    assert r.json()["data"]["scope"] == "station"
    listed = authed_client.get("/api/tokens").json()["data"]
    assert {t["scope"] for t in listed} == {"station"}
    audit = authed_client.get("/api/audit").json()["data"]
    assert any("scope=station" in (row.get("comment") or "") for row in audit)


def test_station_token_cannot_be_read_only(authed_client):
    r = authed_client.post(
        "/api/tokens", json={"label": "x", "scope": "station", "read_only": True}
    )
    assert r.status_code == 422, r.text


def test_default_scope_is_full(authed_client):
    r = authed_client.post("/api/tokens", json={"label": "agent"})
    assert r.json()["data"]["scope"] == "full"


# --- the scope gate ----------------------------------------------------------------


def test_station_token_reads_a_unit_by_code(authed_client, station):
    unit = _unit(authed_client)
    r = station.get(f"/api/units/by-code/{unit['code']}")
    assert r.status_code == 200, r.text
    assert r.json()["data"]["id"] == unit["id"]


def test_station_token_is_refused_everywhere_else(authed_client, station, db):
    unit = _unit(authed_client)
    uid, code = unit["id"], unit["code"]
    part_id = unit["part_id"]
    before = db.execute(select(func.count()).select_from(AuditLog)).scalar_one()
    refused = [
        ("get", "/api/parts", None),
        ("get", f"/api/parts/{part_id}", None),
        ("patch", f"/api/parts/{part_id}", {"name": "x"}),
        ("get", "/api/units", None),
        ("post", "/api/units", {"part_id": part_id, "kind": "board"}),
        ("get", f"/api/units/{uid}", None),
        ("patch", f"/api/units/{uid}", {"note": "x"}),
        ("get", f"/api/units/{uid}/events", None),
        ("post", f"/api/units/{uid}/events", {"kind": "note", "payload": {}}),
        ("post", f"/api/units/{uid}/move", {"place_id": uid}),
        ("post", f"/api/units/{uid}/state", {"state": "tested"}),
        ("post", f"/api/units/{uid}/identifiers", {"kind": "imei", "value": "1"}),
        ("get", "/api/places", None),
        ("post", "/api/places", {"name": "x", "kind": "site"}),
        ("get", "/api/storage", None),
        ("post", "/api/stock/add", {"part_id": part_id, "quantity": 1}),
        ("get", "/api/audit", None),
        ("get", "/api/auth/me", None),
        ("get", "/api/tokens", None),
        ("post", "/api/tokens", {"label": "escalate"}),
        ("get", "/api/workspaces", None),
        ("get", f"/api/codes/{code}", None),
        ("get", "/api/search?q=x", None),
        ("get", "/api/projects", None),
        ("get", "/api/categories", None),
        ("get", f"/api/attachments/by-object/unit/{uid}", None),
        ("get", "/api/units/by-code/", None),
    ]
    for method, path, body in refused:
        kwargs = {"json": body} if body is not None else {}
        r = getattr(station, method)(path, **kwargs)
        assert r.status_code == 403, f"{method.upper()} {path}: {r.status_code} {r.text}"
        assert r.json()["code"] == "auth.token_scope", path
    # Wrong method on an allowed path never reaches a handler.
    assert station.get(f"/api/units/by-code/{code}/events").status_code == 405
    assert station.delete(f"/api/units/by-code/{code}").status_code == 405
    # The generic attachments upload stays closed: a station attaches only
    # through the by-code route.
    r = station.post(
        "/api/attachments",
        data={"object_type": "unit", "object_id": uid},
        files={"file": ("r.pdf", PDF, "application/pdf")},
    )
    assert r.status_code == 403
    # KiCad answers 404 to every refused credential by design.
    assert station.get("/api/kicad/v1/").status_code == 404
    after = db.execute(select(func.count()).select_from(AuditLog)).scalar_one()
    assert after == before
    assert len(_events(db, uid)) == 1  # just `created`


def test_full_token_and_cookie_are_not_narrowed(authed_client):
    full = _bench(_mint(authed_client))
    assert full.get("/api/parts").status_code == 200
    unit = _unit(authed_client)
    r = full.post(
        f"/api/units/by-code/{unit['code']}/events",
        json={"kind": "note", "payload": {"text": "hi"}, "idempotency_key": "k-full"},
    )
    assert r.status_code == 201, r.text
    r = authed_client.post(
        f"/api/units/by-code/{unit['code']}/events",
        json={"kind": "note", "payload": {"text": "hi"}, "idempotency_key": "k-cookie"},
    )
    assert r.status_code == 201, r.text


def test_viewer_station_token_cannot_post(authed_client):
    unit = _unit(authed_client)
    email = "viewer-station@x.com"
    invite = authed_client.post("/api/invitations", json={"email": email, "role": "viewer"})
    assert invite.status_code in (200, 201), invite.text
    viewer = TestClient(app)
    signup_user(viewer, email=email)
    viewer.post("/api/invitations/accept", json={"token": invite.json()["data"]["token"]})
    host_ws = authed_client.get("/api/auth/me").json()["data"]["workspaces"][0]["id"]
    assert viewer.post(f"/api/workspaces/{host_ws}/switch").status_code == 200
    bench = _bench(_mint(viewer, scope="station"))
    assert bench.get(f"/api/units/by-code/{unit['code']}").status_code == 200
    r = bench.post(
        f"/api/units/by-code/{unit['code']}/events",
        json={"kind": "note", "payload": {}, "idempotency_key": "v-1"},
    )
    assert r.status_code == 403, r.text


# --- bench events --------------------------------------------------------------------


def test_flash_report_is_recorded_once(authed_client, station, db):
    unit = _unit(authed_client)
    body = {
        "kind": "fw_flashed",
        "payload": {
            "fw_version": "2.1.0",
            "fw_image_sha256": SHA.upper(),
            "tool": "nrfjprog 10.24",
            "result": "ok",
        },
        "idempotency_key": "flash-7f3a",
        "occurred_at": _now(),
    }
    first = station.post(f"/api/units/by-code/{unit['code']}/events", json=body)
    assert first.status_code == 201, first.text
    retry = station.post(f"/api/units/by-code/{unit['code']}/events", json=body)
    assert retry.status_code == 201, retry.text
    assert retry.json()["data"]["replayed"] is True
    assert retry.json()["data"]["event"]["id"] == first.json()["data"]["event"]["id"]

    flashes = _events(db, unit["id"], "fw_flashed")
    assert len(flashes) == 1
    event = flashes[0]
    assert event.station == "flash-bench-1"  # the token's label
    assert event.actor_token_id is not None
    assert event.payload["fw_image_sha256"] == SHA
    assert event.payload["tool"] == "nrfjprog 10.24"
    detail = station.get(f"/api/units/by-code/{unit['code']}").json()["data"]
    assert detail["fw_version"] == "2.1.0"
    audits = db.execute(
        select(AuditLog).where(AuditLog.action == "unit.event_recorded")
    ).scalars().all()
    assert len(audits) == 1 and audits[0].comment == "kind=fw_flashed"
    _cache_matches_log(db, unit["id"])


def test_failed_flash_keeps_the_old_firmware(authed_client, station, db):
    unit = _unit(authed_client, fw_version="1.0.0")
    r = station.post(
        f"/api/units/by-code/{unit['code']}/events",
        json={
            "kind": "fw_flashed",
            "payload": {"fw_version": "2.0.0", "result": "fail", "tool": "openocd"},
            "idempotency_key": "flash-fail-1",
            "station": "bench-B",
        },
    )
    assert r.status_code == 201, r.text
    assert r.json()["data"]["event"]["station"] == "bench-B"
    db.expire_all()
    assert db.get(Unit, UUID(unit["id"])).fw_version == "1.0.0"
    _cache_matches_log(db, unit["id"])


@pytest.mark.parametrize(
    "payload",
    [
        {"fw_version": "1", "result": "maybe"},
        {"fw_version": "1", "fw_image_sha256": "xyz"},
        {"fw_version": "1", "tool": "t" * 101},
        {"result": "ok"},
    ],
)
def test_bad_flash_payload_is_refused(authed_client, station, payload, db):
    unit = _unit(authed_client)
    r = station.post(
        f"/api/units/by-code/{unit['code']}/events",
        json={"kind": "fw_flashed", "payload": payload, "idempotency_key": "bad"},
    )
    assert r.status_code == 422, r.text
    assert _events(db, unit["id"], "fw_flashed") == []


def test_test_result_with_an_attached_report(authed_client, station, db):
    unit = _unit(authed_client)
    up = station.post(
        f"/api/units/by-code/{unit['code']}/attachments",
        files={"file": ("rf-test.pdf", PDF, "application/pdf")},
    )
    assert up.status_code == 201, up.text
    attachment_id = up.json()["data"]["id"]
    r = station.post(
        f"/api/units/by-code/{unit['code']}/events",
        json={
            "kind": "test_result",
            "payload": {
                "result": "pass",
                "name": "rf-sensitivity",
                "summary": "-98 dBm",
                "attachment_id": attachment_id,
            },
            "idempotency_key": "test-1",
        },
    )
    assert r.status_code == 201, r.text
    assert r.json()["data"]["event"]["payload"]["attachment_id"] == attachment_id
    listed = authed_client.get(f"/api/attachments/by-object/unit/{unit['id']}")
    assert [a["id"] for a in listed.json()["data"]] == [attachment_id]
    assert db.execute(
        select(func.count()).select_from(AuditLog).where(
            AuditLog.action == "unit.attachment_added"
        )
    ).scalar_one() == 1


def test_test_result_rules(authed_client, station):
    unit, other = _unit(authed_client), _unit(authed_client)
    up = station.post(
        f"/api/units/by-code/{other['code']}/attachments",
        files={"file": ("r.pdf", PDF, "application/pdf")},
    )
    foreign_attachment = up.json()["data"]["id"]
    url = f"/api/units/by-code/{unit['code']}/events"
    cases = [
        ({"result": "ok", "name": "x"}, 422),
        ({"result": "pass"}, 422),
        ({"result": "pass", "name": "x", "attachment_id": "nope"}, 422),
        ({"result": "pass", "name": "x", "attachment_id": foreign_attachment}, 404),
    ]
    for i, (payload, expected) in enumerate(cases):
        r = station.post(
            url, json={"kind": "test_result", "payload": payload, "idempotency_key": f"t{i}"}
        )
        assert r.status_code == expected, (payload, r.text)


def test_identifier_from_the_bench(authed_client, station, db):
    unit = _unit(authed_client)
    body = {
        "kind": "identifier_added",
        "payload": {"kind": "mcu_uid", "value": "E6614C311B4B5A2F"},
        "idempotency_key": "uid-1",
    }
    url = f"/api/units/by-code/{unit['code']}/events"
    assert station.post(url, json=body).status_code == 201
    again = station.post(url, json=body)
    assert again.json()["data"]["replayed"] is True
    # A different key for the same identifier on the same unit is still one row.
    body2 = {**body, "idempotency_key": "uid-2"}
    third = station.post(url, json=body2)
    assert third.status_code == 201, third.text
    assert third.json()["data"]["replayed"] is True
    rows = db.execute(
        select(UnitIdentifier).where(UnitIdentifier.unit_id == UUID(unit["id"]))
    ).scalars().all()
    assert [(r.kind, r.value) for r in rows] == [("mcu_uid", "E6614C311B4B5A2F")]
    assert len(_events(db, unit["id"], "identifier_added")) == 1
    bad = station.post(
        url, json={**body, "payload": {"kind": "serial", "value": "1"}, "idempotency_key": "x"}
    )
    assert bad.status_code == 422


def test_state_change_from_the_bench(authed_client, station, db):
    unit = _unit(authed_client)
    r = station.post(
        f"/api/units/by-code/{unit['code']}/events",
        json={"kind": "state_changed", "payload": {"to": "tested"}, "idempotency_key": "s1"},
    )
    assert r.status_code == 201, r.text
    assert station.get(f"/api/units/by-code/{unit['code']}").json()["data"]["state"] == "tested"
    _cache_matches_log(db, unit["id"])


def test_bench_refuses_other_kinds_and_a_missing_key(authed_client, station):
    unit = _unit(authed_client)
    url = f"/api/units/by-code/{unit['code']}/events"
    for kind in ("moved", "installed", "removed", "modification", "created", "secret_added"):
        r = station.post(url, json={"kind": kind, "payload": {}, "idempotency_key": kind})
        assert r.status_code == 422, kind
    r = station.post(url, json={"kind": "note", "payload": {}})
    assert r.status_code == 422


def test_idempotency_key_reused_for_another_unit_is_a_conflict(authed_client, station):
    a, b = _unit(authed_client), _unit(authed_client)
    body = {"kind": "note", "payload": {}, "idempotency_key": "shared"}
    assert station.post(f"/api/units/by-code/{a['code']}/events", json=body).status_code == 201
    r = station.post(f"/api/units/by-code/{b['code']}/events", json=body)
    assert r.status_code == 409, r.text


# Offsets from "now" are taken when the test RUNS, not at collection: a
# long suite run would otherwise age "10 minutes ahead" into the past.
@pytest.mark.parametrize(
    "offset",
    [datetime.timedelta(days=-8), datetime.timedelta(minutes=10), None],
    ids=["8-days-back", "10-min-ahead", "no-timezone"],
)
def test_occurred_at_outside_the_window_is_refused(authed_client, station, offset, db):
    occurred_at = (
        (datetime.datetime.now(datetime.UTC) + offset).isoformat()
        if offset is not None
        else "2026-01-01T10:00:00"
    )
    unit = _unit(authed_client)
    r = station.post(
        f"/api/units/by-code/{unit['code']}/events",
        json={"kind": "note", "payload": {}, "idempotency_key": "w", "occurred_at": occurred_at},
    )
    assert r.status_code == 422, r.text
    assert _events(db, unit["id"], "note") == []


def test_backdated_report_within_the_window_keeps_its_time(authed_client, station):
    unit = _unit(authed_client)
    when = datetime.datetime.now(datetime.UTC) - datetime.timedelta(days=2)
    r = station.post(
        f"/api/units/by-code/{unit['code']}/events",
        json={"kind": "note", "payload": {}, "idempotency_key": "late",
              "occurred_at": when.isoformat()},
    )
    assert r.status_code == 201, r.text
    got = datetime.datetime.fromisoformat(r.json()["data"]["event"]["occurred_at"])
    assert abs((got - when).total_seconds()) < 1


def test_unknown_code_is_404(station):
    r = station.post(
        "/api/units/by-code/ZZZZZZZZ/events",
        json={"kind": "note", "payload": {}, "idempotency_key": "z"},
    )
    assert r.status_code == 404
    assert station.get("/api/units/by-code/ZZZZZZZZ").status_code == 404


# --- isolation -------------------------------------------------------------------------


def test_station_token_of_another_workspace_sees_nothing(authed_client, db):
    unit = _unit(authed_client)
    outsider = TestClient(app)
    signup_user(outsider)
    bench = _bench(_mint(outsider, scope="station"))
    code = unit["code"]
    assert bench.get(f"/api/units/by-code/{code}").status_code == 404
    r = bench.post(
        f"/api/units/by-code/{code}/events",
        json={"kind": "note", "payload": {}, "idempotency_key": "x-ws"},
    )
    assert r.status_code == 404
    r = bench.post(
        f"/api/units/by-code/{code}/attachments",
        files={"file": ("r.pdf", PDF, "application/pdf")},
    )
    assert r.status_code == 404
    assert len(_events(db, unit["id"])) == 1


def test_idempotency_keys_are_per_workspace(authed_client):
    mine = _unit(authed_client)
    outsider = TestClient(app)
    signup_user(outsider)
    theirs = _unit(outsider)
    body = {"kind": "note", "payload": {}, "idempotency_key": "same-key"}
    a = _bench(_mint(authed_client, scope="station"))
    b = _bench(_mint(outsider, scope="station"))
    assert a.post(f"/api/units/by-code/{mine['code']}/events", json=body).status_code == 201
    r = b.post(f"/api/units/by-code/{theirs['code']}/events", json=body)
    assert r.status_code == 201
    assert r.json()["data"]["replayed"] is False


def test_attachment_from_another_workspace_is_not_accepted(authed_client):
    mine = _unit(authed_client)
    outsider = TestClient(app)
    signup_user(outsider)
    theirs = _unit(outsider)
    up = outsider.post(
        f"/api/units/by-code/{theirs['code']}/attachments",
        files={"file": ("r.pdf", PDF, "application/pdf")},
    )
    assert up.status_code == 201, up.text
    r = authed_client.post(
        f"/api/units/by-code/{mine['code']}/events",
        json={
            "kind": "test_result",
            "payload": {"result": "pass", "name": "x", "attachment_id": up.json()["data"]["id"]},
            "idempotency_key": "xa",
        },
    )
    assert r.status_code == 404
