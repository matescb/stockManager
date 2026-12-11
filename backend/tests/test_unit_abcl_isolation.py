"""Workspace isolation for the ABCL routes and unit_abcl_snapshots (ADR-0038).

Workspace B probes every ABCL route with workspace A's ids: all 404,
nothing written. A's tree never leaks a B unit (or the other way round),
and the WS001 trigger refuses a snapshot row pointing at a foreign unit.
"""

from __future__ import annotations

import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select, text
from sqlalchemy.exc import DBAPIError

from app.domain.units.models import UnitAbclSnapshot
from app.main import app
from tests._factories import signup_user


def _client() -> tuple[TestClient, str]:
    c = TestClient(app)
    ws = signup_user(c, email=f"u-{uuid.uuid4().hex[:8]}@x.com").json()["data"]["workspace_id"]
    return c, ws


@pytest.fixture
def two(db):
    a, ws_a = _client()
    b, ws_b = _client()
    part = a.post("/api/parts", json={"name": "A dev", "part_type": "local"}).json()["data"]["id"]
    dev = a.post("/api/units", json={"part_id": part, "kind": "device"}).json()["data"]
    sim = a.post("/api/units", json={"part_id": part, "kind": "sim"}).json()["data"]
    a.post(f"/api/units/{dev['id']}/install", json={"child_unit_id": sim["id"]})
    r = a.post(f"/api/units/{dev['id']}/abcl/snapshots", json={"reason": "ship"})
    assert r.status_code == 201, r.text
    b_part = b.post("/api/parts", json={"name": "B", "part_type": "local"}).json()["data"]["id"]
    b_dev = b.post("/api/units", json={"part_id": b_part, "kind": "device"}).json()["data"]
    return {"a": a, "b": b, "ws_a": ws_a, "ws_b": ws_b, "dev": dev, "sim": sim, "b_dev": b_dev}


def test_every_abcl_route_is_404_across_workspaces(two, db):
    b, dev = two["b"], two["dev"]
    before = db.execute(select(func.count()).select_from(UnitAbclSnapshot)).scalar_one()
    probes = [
        ("get", f"/api/units/{dev['id']}/abcl", None),
        ("get", f"/api/units/{dev['id']}/abcl?format=csv", None),
        ("get", f"/api/units/{dev['id']}/abcl?format=json", None),
        ("get", f"/api/units/by-code/{dev['code']}/abcl", None),
        ("get", f"/api/units/{dev['id']}/abcl/snapshots", None),
        ("post", f"/api/units/{dev['id']}/abcl/snapshots", {"reason": "pwned"}),
        ("get", f"/api/units/{dev['id']}/abcl/snapshots/1", None),
        ("get", f"/api/units/{dev['id']}/abcl/snapshots/1?format=csv", None),
        ("get", f"/api/units/{dev['id']}/abcl/diff?from=1", None),
    ]
    for method, path, body in probes:
        kwargs = {"json": body} if body is not None else {}
        r = getattr(b, method)(path, **kwargs)
        assert r.status_code == 404, (method, path, r.status_code, r.text)
    after = db.execute(select(func.count()).select_from(UnitAbclSnapshot)).scalar_one()
    assert after == before


def test_own_snapshot_numbering_and_tree_are_per_workspace(two):
    b, b_dev = two["b"], two["b_dev"]["id"]
    r = b.post(f"/api/units/{b_dev}/abcl/snapshots", json={})
    assert r.status_code == 201, r.text
    assert r.json()["data"]["version"] == 1
    items = b.get(f"/api/units/{b_dev}/abcl").json()["data"]["items"]
    assert [i["unit_id"] for i in items] == [b_dev]
    a_items = two["a"].get(f"/api/units/{two['dev']['id']}/abcl").json()["data"]["items"]
    assert {i["unit_id"] for i in a_items} == {two["dev"]["id"], two["sim"]["id"]}


def test_snapshot_trigger_refuses_a_foreign_unit(two, db):
    with pytest.raises(DBAPIError) as exc:
        with db.begin_nested():
            db.execute(
                text(
                    "INSERT INTO unit_abcl_snapshots "
                    "(id, workspace_id, unit_id, version, content, created_at) "
                    "VALUES (gen_random_uuid(), :ws, :unit, 1, '{}'::jsonb, now())"
                ),
                {"ws": two["ws_b"], "unit": two["dev"]["id"]},
            )
    assert "WS001" in str(exc.value) or "not in workspace" in str(exc.value)
