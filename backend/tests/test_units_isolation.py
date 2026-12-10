"""Workspace isolation for /api/units and /api/places (ADR-0038).

Every route is probed from workspace B with workspace A's ids: reads and
writes alike must answer 404 (never 403, never a leak), and nothing in A
may change. Plus the DB-side WS001 trigger on each new table.
"""

from __future__ import annotations

import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select, text
from sqlalchemy.exc import DBAPIError

from app.domain.units.models import Unit, UnitEvent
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
    part = a.post("/api/parts", json={"name": "A board", "part_type": "local"}).json()["data"]["id"]
    shelf = a.post("/api/storage", json={"name": "A shelf"}).json()["data"]["id"]
    place = a.post("/api/places", json={"name": "A site", "kind": "site"}).json()["data"]["id"]
    parent = a.post("/api/units", json={"part_id": part, "kind": "device"}).json()["data"]
    child = a.post("/api/units", json={"part_id": part, "kind": "module"}).json()["data"]
    a.post(f"/api/units/{parent['id']}/install", json={"child_unit_id": child["id"]})
    a.post(f"/api/units/{child['id']}/identifiers", json={"kind": "imei", "value": "35-A"})
    b_part = b.post("/api/parts", json={"name": "B", "part_type": "local"}).json()["data"]["id"]
    b_unit = b.post("/api/units", json={"part_id": b_part, "kind": "board"}).json()["data"]
    b_shelf = b.post("/api/storage", json={"name": "B shelf"}).json()["data"]["id"]
    return {
        "a": a, "b": b, "ws_a": ws_a, "ws_b": ws_b, "part": part, "shelf": shelf,
        "place": place, "parent": parent, "child": child, "b_unit": b_unit,
        "b_part": b_part, "b_shelf": b_shelf,
    }


def _probes(t):
    p, c, place = t["parent"]["id"], t["child"]["id"], t["place"]
    return [
        ("get", f"/api/units/{p}", None),
        ("get", f"/api/units/by-code/{t['parent']['code']}", None),
        ("patch", f"/api/units/{p}", {"note": "pwned"}),
        ("get", f"/api/units/{p}/events", None),
        ("post", f"/api/units/{p}/events", {"kind": "note", "payload": {"t": "x"}}),
        ("post", f"/api/units/{p}/move", {"storage_location_id": t["b_shelf"]}),
        ("post", f"/api/units/{p}/state", {"state": "scrapped"}),
        ("post", f"/api/units/{p}/install", {"child_unit_id": t["b_unit"]["id"]}),
        ("post", f"/api/units/{p}/remove", {"child_unit_id": c}),
        ("post", f"/api/units/{c}/identifiers", {"kind": "mac", "value": "00:11"}),
        ("get", f"/api/places/{place}", None),
        ("patch", f"/api/places/{place}", {"note": "pwned"}),
        ("post", f"/api/places/{place}/archive", None),
        ("post", f"/api/places/{place}/restore", None),
    ]


def test_every_unit_and_place_route_is_404_across_workspaces(two, db):
    b = two["b"]
    before = db.execute(select(func.count()).select_from(UnitEvent)).scalar_one()
    for method, path, body in _probes(two):
        kwargs = {"json": body} if body is not None else {}
        r = getattr(b, method)(path, **kwargs)
        assert r.status_code == 404, (method, path, r.status_code, r.text)
    assert db.execute(select(func.count()).select_from(UnitEvent)).scalar_one() == before
    parent = db.get(Unit, uuid.UUID(two["parent"]["id"]))
    db.refresh(parent)
    assert parent.note is None and parent.state == "received"


def test_foreign_ids_in_bodies_are_404(two):
    """B's own unit, A's referenced rows: every cross-table reference is checked."""
    b, bu = two["b"], two["b_unit"]["id"]
    probes = [
        ("/api/units", {"part_id": two["part"], "kind": "board"}),
        ("/api/units", {"part_id": two["b_part"], "kind": "board", "place_id": two["place"]}),
        (
            "/api/units",
            {"part_id": two["b_part"], "kind": "board", "storage_location_id": two["shelf"]},
        ),
        (
            "/api/units",
            {"part_id": two["b_part"], "kind": "board", "parent_unit_id": two["parent"]["id"]},
        ),
        (f"/api/units/{bu}/move", {"place_id": two["place"]}),
        (f"/api/units/{bu}/move", {"storage_location_id": two["shelf"]}),
        (f"/api/units/{bu}/install", {"child_unit_id": two["child"]["id"]}),
        (
            f"/api/units/{bu}/events",
            {"kind": "installed", "payload": {"parent_unit_id": two["parent"]["id"]}},
        ),
        ("/api/places", {"name": "x", "kind": "site", "parent_place_id": two["place"]}),
    ]
    for path, body in probes:
        r = b.post(path, json=body)
        assert r.status_code == 404, (path, body, r.text)


def test_lists_and_identifier_uniqueness_are_workspace_scoped(two):
    a, b = two["a"], two["b"]
    assert [u["id"] for u in b.get("/api/units").json()["data"]] == [two["b_unit"]["id"]]
    assert b.get("/api/places").json()["data"] == []
    assert b.get("/api/units", params={"q": "35-A"}).json()["data"] == []
    # The same IMEI may exist in another workspace.
    r = b.post(
        f"/api/units/{two['b_unit']['id']}/identifiers", json={"kind": "imei", "value": "35-A"}
    )
    assert r.status_code == 201, r.text
    assert len(a.get("/api/units").json()["data"]) == 2


@pytest.mark.parametrize(
    ("table", "column"),
    [
        ("units", "part_id"),
        ("units", "storage_location_id"),
        ("units", "place_id"),
        ("units", "parent_unit_id"),
    ],
)
def test_units_trigger_refuses_foreign_refs(two, db, table, column):
    refs = {
        "part_id": two["part"],
        "storage_location_id": two["shelf"],
        "place_id": two["place"],
        "parent_unit_id": two["parent"]["id"],
    }
    with pytest.raises(DBAPIError) as exc:
        with db.begin_nested():
            db.execute(
                text(f"UPDATE {table} SET {column} = :ref WHERE id = :id"),
                {"ref": refs[column], "id": two["b_unit"]["id"]},
            )
    assert "WS001" in str(exc.value) or "not in workspace" in str(exc.value)


@pytest.mark.parametrize("table", ["unit_identifiers", "unit_events"])
def test_child_tables_refuse_foreign_unit(two, db, table):
    extra = (
        ("kind, value", "'imei', 'x'")
        if table == "unit_identifiers"
        else ("kind, payload, occurred_at, recorded_at", "'note', '{}'::jsonb, now(), now()")
    )
    created = ", created_at" if table == "unit_identifiers" else ""
    created_v = ", now()" if table == "unit_identifiers" else ""
    with pytest.raises(DBAPIError):
        with db.begin_nested():
            db.execute(
                text(
                    f"INSERT INTO {table} (id, workspace_id, unit_id, {extra[0]}{created}) "
                    f"VALUES (gen_random_uuid(), :ws, :unit, {extra[1]}{created_v})"
                ),
                {"ws": two["ws_b"], "unit": two["parent"]["id"]},
            )


def test_places_trigger_refuses_foreign_parent(two, db):
    b_place = two["b"].post("/api/places", json={"name": "B", "kind": "site"}).json()["data"]["id"]
    with pytest.raises(DBAPIError):
        with db.begin_nested():
            db.execute(
                text("UPDATE places SET parent_place_id = :p WHERE id = :id"),
                {"p": two["place"], "id": b_place},
            )
