"""Units core (ADR-0038): event log == cache, the stock rule, containment."""

from __future__ import annotations

import ast
from decimal import Decimal
from pathlib import Path
from uuid import UUID

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.exc import DBAPIError

from app.domain.audit.models import AuditLog
from app.domain.stock.models import StockEntry
from app.domain.stock.service import current_quantity
from app.domain.units import service as units_service
from app.domain.units.models import Unit, UnitEvent
from tests._factories import blank_stickers

APP_DIR = Path(__file__).resolve().parent.parent / "app"


# --- helpers -----------------------------------------------------------------


def _part(client, name="Board A") -> str:
    r = client.post("/api/parts", json={"name": name, "part_type": "local"})
    assert r.status_code == 201, r.text
    return r.json()["data"]["id"]


def _storage(client, name) -> str:
    r = client.post("/api/storage", json={"name": name})
    assert r.status_code == 201, r.text
    return r.json()["data"]["id"]


def _place(client, name="ACME", kind="customer", **extra) -> str:
    r = client.post("/api/places", json={"name": name, "kind": kind, **extra})
    assert r.status_code == 201, r.text
    return r.json()["data"]["id"]


def _lot(client, part_id, qty, storage_id=None) -> str:
    body = {"part_id": part_id, "quantity": qty, "lot": {"name": "JLC batch"}}
    if storage_id:
        body["storage_location_id"] = storage_id
    r = client.post("/api/stock/add", json=body)
    assert r.status_code == 200, r.text
    return r.json()["data"]["lot_id"]


def _unit(client, part_id, **extra) -> dict:
    r = client.post("/api/units", json={"part_id": part_id, "kind": "board", **extra})
    assert r.status_code == 201, r.text
    return r.json()["data"]


def _ws_id(db) -> UUID:
    return db.execute(select(Unit.workspace_id).limit(1)).scalar_one()


def _assert_cache_matches_log(db, unit_id: str) -> None:
    unit = db.get(Unit, UUID(unit_id))
    db.refresh(unit)
    replayed = units_service.replay(db, workspace_id=unit.workspace_id, unit_id=unit.id)
    assert units_service.cache_of(unit) == replayed


def _lot_qty(db, part_id, lot_id) -> Decimal:
    ws = db.execute(select(Unit.workspace_id).limit(1)).scalar_one()
    return current_quantity(db, workspace_id=ws, part_id=UUID(part_id), lot_id=UUID(lot_id))


def _units_outside(db, lot_id) -> int:
    rows = db.execute(select(Unit).where(Unit.source_lot_id == UUID(lot_id))).scalars()
    return sum(0 if units_service.in_owner_stock(units_service.cache_of(u)) else 1 for u in rows)


# --- creation, code, detail ------------------------------------------------------


def test_create_mints_code_and_writes_created_event(authed_client, db):
    part = _part(authed_client)
    shelf = _storage(authed_client, "Shelf 1")
    u = _unit(authed_client, part, storage_location_id=shelf, hw_revision="r2")
    assert len(u["code"]) == 8
    assert u["state"] == "received"
    assert u["effective_whereabouts"]["storage_location_id"] == shelf

    r = authed_client.get(f"/api/units/by-code/{u['code'].lower()}")
    assert r.status_code == 200, r.text
    assert r.json()["data"]["id"] == u["id"]

    events = authed_client.get(f"/api/units/{u['id']}/events").json()["data"]
    assert [e["kind"] for e in events] == ["created"]
    _assert_cache_matches_log(db, u["id"])


def test_create_claims_preprinted_code_and_refuses_duplicates(authed_client):
    part = _part(authed_client)
    blank_stickers(authed_client, ["7K2M9QX4"])
    u = _unit(authed_client, part, code="7k2m-9qx4")
    assert u["code"] == "7K2M9QX4"
    r = authed_client.post(
        "/api/units", json={"part_id": part, "kind": "board", "code": "7K2M9QX4"}
    )
    assert r.status_code == 409
    assert r.json()["code"] == "unit.code_taken"
    # A code that was never minted as a blank sticker here is refused.
    r = authed_client.post(
        "/api/units", json={"part_id": part, "kind": "board", "code": "HHHH3333"}
    )
    assert r.status_code == 422, r.text
    assert r.json()["code"] == "unit.code_unknown"


def test_by_code_for_a_non_unit_code_is_404(authed_client):
    part = _part(authed_client)
    code = authed_client.post(
        "/api/codes", json={"entity_type": "part", "entity_id": part}
    ).json()["data"]["code"]
    assert authed_client.get(f"/api/units/by-code/{code}").status_code == 404


def test_create_is_idempotent_on_key(authed_client, db):
    part = _part(authed_client)
    first = _unit(authed_client, part, idempotency_key="station-1:abc")
    r = authed_client.post(
        "/api/units",
        json={"part_id": part, "kind": "board", "idempotency_key": "station-1:abc"},
    )
    assert r.status_code == 201
    assert r.json()["data"]["id"] == first["id"]
    assert r.json()["data"]["replayed"] is True
    assert db.execute(select(func.count()).select_from(Unit)).scalar_one() == 1


def test_patch_only_note_and_hw_revision(authed_client):
    part = _part(authed_client)
    u = _unit(authed_client, part)
    r = authed_client.patch(f"/api/units/{u['id']}", json={"note": "rework R12"})
    assert r.status_code == 200
    assert r.json()["data"]["note"] == "rework R12"
    r = authed_client.patch(f"/api/units/{u['id']}", json={"state": "deployed"})
    assert r.status_code == 422


# --- event log is truth ---------------------------------------------------------------


def test_cache_equals_replayed_log_after_a_lifetime(authed_client, db):
    part = _part(authed_client)
    shelf = _storage(authed_client, "Shelf")
    other = _storage(authed_client, "Bench")
    site = _place(authed_client, "Site 7", "site")
    device = _unit(authed_client, part, storage_location_id=shelf)
    modem = _unit(authed_client, part)
    d, m = device["id"], modem["id"]

    steps = [
        ("post", f"/api/units/{d}/state", {"state": "assembled"}),
        ("post", f"/api/units/{d}/events", {
            "kind": "fw_flashed",
            "payload": {"fw_version": "1.2.0", "fw_image_sha256": "AB" * 32},
            "station": "flash-1",
        }),
        ("post", f"/api/units/{d}/events", {
            "kind": "test_result", "payload": {"result": "pass", "name": "smoke"},
        }),
        ("post", f"/api/units/{d}/install", {"child_unit_id": m}),
        ("post", f"/api/units/{d}/move", {"storage_location_id": other}),
        ("post", f"/api/units/{d}/move", {"place_id": site}),
        ("post", f"/api/units/{d}/remove", {"child_unit_id": m, "storage_location_id": shelf}),
        ("post", f"/api/units/{m}/identifiers", {"kind": "imei", "value": "490154203237518"}),
        ("post", f"/api/units/{d}/events", {"kind": "note", "payload": {"text": "hi"}}),
    ]
    for method, path, body in steps:
        r = getattr(authed_client, method)(path, json=body)
        assert r.status_code in (200, 201), (path, r.text)

    for unit_id in (d, m):
        _assert_cache_matches_log(db, unit_id)
    detail = authed_client.get(f"/api/units/{d}").json()["data"]
    assert detail["fw_version"] == "1.2.0"
    assert detail["fw_image_sha256"] == "ab" * 32
    assert detail["place_id"] == site
    flashed = db.execute(select(UnitEvent).where(UnitEvent.kind == "fw_flashed")).scalar_one()
    assert flashed.station == "flash-1"
    assert flashed.actor_user_id is not None


def test_unit_events_are_append_only(authed_client, db):
    part = _part(authed_client)
    u = _unit(authed_client, part)
    with pytest.raises(DBAPIError):
        with db.begin_nested():
            db.execute(text("UPDATE unit_events SET station = 'x'"))
    with pytest.raises(DBAPIError):
        with db.begin_nested():
            db.execute(text("DELETE FROM unit_events"))
    assert db.execute(
        select(func.count()).select_from(UnitEvent).where(UnitEvent.unit_id == UUID(u["id"]))
    ).scalar_one() == 1


def test_unit_events_go_with_their_unit_on_hard_delete(authed_client, db):
    part = _part(authed_client)
    u = _unit(authed_client, part)
    with db.begin_nested():
        db.execute(text("DELETE FROM units WHERE id = :id"), {"id": u["id"]})
    assert db.execute(select(func.count()).select_from(UnitEvent)).scalar_one() == 0


def test_only_record_event_writes_cached_columns():
    """Static pin: no module outside domain/units/service.py assigns a cache column."""
    offenders = []
    for path in APP_DIR.rglob("*.py"):
        if path.name == "service.py" and path.parent.name == "units":
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Assign):
                continue
            for target in node.targets:
                if (
                    isinstance(target, ast.Attribute)
                    and isinstance(target.value, ast.Name)
                    and target.value.id in {"unit", "child", "parent", "u"}
                    and target.attr in units_service.CACHE_FIELDS
                ):
                    offenders.append(f"{path}:{node.lineno}")
    assert offenders == []


def test_generic_event_post_rejects_unpostable_kinds(authed_client):
    part = _part(authed_client)
    u = _unit(authed_client, part)
    for kind in ("created", "identifier_added", "secret_added"):
        r = authed_client.post(f"/api/units/{u['id']}/events", json={"kind": kind})
        assert r.status_code == 422, kind


@pytest.mark.parametrize("field", ["storage_location_id", "place_id"])
@pytest.mark.parametrize("value", ["bin-3", 42])
def test_malformed_location_id_in_an_event_payload_is_422(authed_client, field, value):
    part = _part(authed_client)
    parent = _unit(authed_client, part)["id"]
    child = _unit(authed_client, part)["id"]
    r = authed_client.post(
        f"/api/units/{child}/events", json={"kind": "moved", "payload": {field: value}}
    )
    assert r.status_code == 422, r.text
    assert r.json()["code"] == "unit.invalid"
    installed = authed_client.post(
        f"/api/units/{parent}/install", json={"child_unit_id": child}
    )
    assert installed.status_code == 200, installed.text
    r = authed_client.post(
        f"/api/units/{child}/events", json={"kind": "removed", "payload": {field: value}}
    )
    assert r.status_code == 422, r.text
    assert r.json()["code"] == "unit.invalid"


def test_event_idempotency_key_dedupes(authed_client, db):
    part = _part(authed_client)
    u = _unit(authed_client, part)
    body = {"state": "flashed", "idempotency_key": "flash-42"}
    first = authed_client.post(f"/api/units/{u['id']}/state", json=body)
    again = authed_client.post(f"/api/units/{u['id']}/state", json=body)
    assert first.status_code == again.status_code == 200
    assert again.json()["data"]["replayed"] is True
    assert again.json()["data"]["event"]["id"] == first.json()["data"]["event"]["id"]
    count = db.execute(
        select(func.count()).select_from(AuditLog).where(AuditLog.action == "unit.state_changed")
    ).scalar_one()
    assert count == 1


# --- containment ---------------------------------------------------------------------


def test_containment_cycle_is_refused(authed_client):
    part = _part(authed_client)
    a, b, c = (_unit(authed_client, part)["id"] for _ in range(3))
    for parent, child in ((a, b), (b, c)):
        r = authed_client.post(f"/api/units/{parent}/install", json={"child_unit_id": child})
        assert r.status_code == 200
    r = authed_client.post(f"/api/units/{c}/install", json={"child_unit_id": a})
    assert r.status_code == 409
    assert r.json()["code"] == "unit.containment_cycle"
    r = authed_client.post(f"/api/units/{a}/install", json={"child_unit_id": a})
    assert r.status_code == 409


def test_effective_whereabouts_follow_the_parent_chain(authed_client):
    part = _part(authed_client)
    site = _place(authed_client, "Pumping station", "site")
    device = _unit(authed_client, part, place_id=site)["id"]
    modem = _unit(authed_client, part)["id"]
    sim = _unit(authed_client, part)["id"]
    authed_client.post(f"/api/units/{device}/install", json={"child_unit_id": modem})
    authed_client.post(f"/api/units/{modem}/install", json={"child_unit_id": sim})
    where = authed_client.get(f"/api/units/{sim}").json()["data"]["effective_whereabouts"]
    assert where == {
        "storage_location_id": None,
        "place_id": site,
        "via_parent_unit_ids": [modem, device],
    }
    children = authed_client.get(f"/api/units/{device}").json()["data"]["children"]
    assert [c["id"] for c in children] == [modem]
    # A contained unit cannot be moved on its own.
    r = authed_client.post(f"/api/units/{sim}/move", json={"place_id": site})
    assert r.status_code == 409


def test_remove_requires_the_child_to_be_in_that_parent(authed_client):
    part = _part(authed_client)
    a, b, c = (_unit(authed_client, part)["id"] for _ in range(3))
    authed_client.post(f"/api/units/{a}/install", json={"child_unit_id": b})
    r = authed_client.post(f"/api/units/{c}/remove", json={"child_unit_id": b})
    assert r.status_code == 409


# --- the stock rule ---------------------------------------------------------------------


def test_stock_rule_total_plus_outside_is_invariant(authed_client, db):
    part = _part(authed_client)
    shelf = _storage(authed_client, "Board shelf")
    lot = _lot(authed_client, part, 5, shelf)
    site = _place(authed_client, "Customer site", "site")
    boards = [
        _unit(authed_client, part, source_lot_id=lot, storage_location_id=shelf)["id"]
        for _ in range(3)
    ]
    device = _unit(authed_client, part)["id"]  # no lot: never touches the ledger

    def invariant() -> Decimal:
        return _lot_qty(db, part, lot) + _units_outside(db, lot)

    # Individualising changes no ledger row.
    assert _lot_qty(db, part, lot) == 5
    assert invariant() == 5

    ops = [
        (f"/api/units/{device}/install", {"child_unit_id": boards[0]}, 4),
        (f"/api/units/{boards[1]}/move", {"place_id": site}, 3),
        (f"/api/units/{boards[2]}/state", {"state": "scrapped"}, 2),
        (f"/api/units/{boards[2]}/state", {"state": "returned"}, 3),
        (
            f"/api/units/{device}/remove",
            {"child_unit_id": boards[0], "storage_location_id": shelf},
            4,
        ),
        (f"/api/units/{boards[1]}/move", {"storage_location_id": shelf}, 5),
        (f"/api/units/{device}/move", {"place_id": site}, 5),
    ]
    for path, body, expected in ops:
        r = authed_client.post(path, json=body)
        assert r.status_code == 200, (path, r.text)
        assert _lot_qty(db, part, lot) == expected, path
        assert invariant() == 5, path

    kinds = db.execute(
        select(StockEntry.operation_type, func.count())
        .where(StockEntry.lot_id == UUID(lot))
        .group_by(StockEntry.operation_type)
    ).all()
    assert dict(kinds) == {"add": 1, "unit_out": 3, "unit_return": 3}
    for b in boards:
        _assert_cache_matches_log(db, b)


def test_stock_rule_refuses_when_the_lot_is_empty(authed_client, db):
    """Units outnumber the lot once its count is adjusted down after intake."""
    part = _part(authed_client)
    lot = _lot(authed_client, part, 2)
    site = _place(authed_client)
    a = _unit(authed_client, part, source_lot_id=lot)["id"]
    b = _unit(authed_client, part, source_lot_id=lot)["id"]
    r = authed_client.post(f"/api/lots/{lot}/adjust-count", json={"actual_quantity": 1})
    assert r.status_code == 200, r.text
    assert authed_client.post(f"/api/units/{a}/move", json={"place_id": site}).status_code == 200
    r = authed_client.post(f"/api/units/{b}/move", json={"place_id": site})
    assert r.status_code == 409
    assert r.json()["code"] == "unit.stock_rule"
    _assert_cache_matches_log(db, b)


def test_created_outside_stock_takes_one_from_the_lot(authed_client, db):
    part = _part(authed_client)
    lot = _lot(authed_client, part, 2)
    site = _place(authed_client)
    _unit(authed_client, part, source_lot_id=lot, place_id=site)
    assert _lot_qty(db, part, lot) == 1


def test_source_lot_must_hold_the_same_part(authed_client):
    part = _part(authed_client)
    other = _part(authed_client, "Other")
    lot = _lot(authed_client, other, 2)
    r = authed_client.post(
        "/api/units", json={"part_id": part, "kind": "board", "source_lot_id": lot}
    )
    assert r.status_code == 422


def test_units_never_insert_stock_entries_directly():
    """The ledger rows are built in domain/stock/service.py only."""
    for path in (APP_DIR / "domain" / "units").rglob("*.py"):
        assert "StockEntry(" not in path.read_text(encoding="utf-8"), path
    assert "StockEntry(" not in (APP_DIR / "api" / "routes" / "units.py").read_text()


# --- identifiers + list filters ---------------------------------------------------------


def test_identifiers_unique_per_kind_and_value(authed_client):
    part = _part(authed_client)
    a = _unit(authed_client, part)["id"]
    b = _unit(authed_client, part)["id"]
    body = {"kind": "mcu_uid", "value": "0x1234ABCD"}
    assert authed_client.post(f"/api/units/{a}/identifiers", json=body).status_code == 201
    again = authed_client.post(f"/api/units/{a}/identifiers", json=body)
    assert again.status_code == 201 and again.json()["data"]["replayed"] is True
    r = authed_client.post(f"/api/units/{b}/identifiers", json=body)
    assert r.status_code == 409
    assert r.json()["code"] == "unit.identifier_taken"
    hits = authed_client.get("/api/units", params={"q": "1234abcd"}).json()["data"]
    assert [h["id"] for h in hits] == [a]


def test_list_filters(authed_client):
    part = _part(authed_client)
    site = _place(authed_client)
    a = _unit(authed_client, part, place_id=site, state="deployed")["id"]
    b = _unit(authed_client, part, kind="sim")["id"]
    assert [u["id"] for u in authed_client.get(
        "/api/units", params={"place_id": site}).json()["data"]] == [a]
    assert [u["id"] for u in authed_client.get(
        "/api/units", params={"kind": "sim"}).json()["data"]] == [b]
    assert [u["id"] for u in authed_client.get(
        "/api/units", params={"state": "deployed"}).json()["data"]] == [a]
    code = authed_client.get(f"/api/units/{b}").json()["data"]["code"]
    assert [u["id"] for u in authed_client.get(
        "/api/units", params={"q": code}).json()["data"]] == [b]


# --- places ------------------------------------------------------------------------------


def test_places_crud_and_unique_active_name(authed_client):
    customer = _place(authed_client, "ACME", "customer")
    site = _place(authed_client, "ACME plant 2", "site", parent_place_id=customer)
    r = authed_client.post("/api/places", json={"name": "ACME", "kind": "customer"})
    assert r.status_code == 409
    r = authed_client.patch(f"/api/places/{customer}", json={"parent_place_id": site})
    assert r.status_code == 409  # cycle
    assert authed_client.post(f"/api/places/{customer}/archive").status_code == 200
    assert _place(authed_client, "ACME", "customer")
    names = [p["name"] for p in authed_client.get("/api/places").json()["data"]]
    assert sorted(names) == ["ACME", "ACME plant 2"]
    r = authed_client.post(f"/api/places/{customer}/restore")
    assert r.status_code == 409  # a new active ACME holds the name


# --- audit ---------------------------------------------------------------------------------


def test_every_unit_mutation_writes_one_audit_row(authed_client, db):
    part = _part(authed_client)
    site = _place(authed_client, "Audit site", "site")
    shelf = _storage(authed_client, "Audit shelf")
    parent = _unit(authed_client, part)["id"]
    child = _unit(authed_client, part)["id"]
    imei = "490154203237518"
    ops = [
        ("post", "/api/units", {"part_id": part, "kind": "sim"}, "unit.created"),
        ("patch", f"/api/units/{parent}", {"note": "n"}, "unit.updated"),
        ("post", f"/api/units/{parent}/events", {"kind": "note"}, "unit.event_recorded"),
        ("post", f"/api/units/{parent}/state", {"state": "tested"}, "unit.state_changed"),
        ("post", f"/api/units/{parent}/move", {"place_id": site}, "unit.moved"),
        ("post", f"/api/units/{parent}/install", {"child_unit_id": child}, "unit.installed"),
        (
            "post",
            f"/api/units/{parent}/remove",
            {"child_unit_id": child, "storage_location_id": shelf},
            "unit.removed",
        ),
        (
            "post",
            f"/api/units/{child}/identifiers",
            {"kind": "imei", "value": imei},
            "unit.identifier_added",
        ),
        ("post", "/api/places", {"name": "P2", "kind": "repair"}, "place.created"),
        ("post", f"/api/places/{site}/archive", None, "place.archived"),
        ("post", f"/api/places/{site}/restore", None, "place.restored"),
    ]
    for method, path, body, action in ops:
        before = db.execute(select(func.count()).select_from(AuditLog)).scalar_one()
        kwargs = {"json": body} if body is not None else {}
        r = getattr(authed_client, method)(path, **kwargs)
        assert r.status_code in (200, 201), (path, r.text)
        rows = db.execute(
            select(AuditLog).order_by(AuditLog.created_at.desc(), AuditLog.id.desc())
        ).scalars().all()
        assert len(rows) == before + 1, path
        row = next(x for x in rows if x.action == action)
        assert row.workspace_id is not None and row.user_id is not None
        assert row.target_type in ("unit", "place")
        assert imei not in (row.comment or "")
