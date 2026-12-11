"""Units intake (ADR-0038): individualising a lot into labelled units.

POST /api/lots/{lot_id}/units turns N pieces of a lot into N units, one
per pre-printed code. It writes no ledger row; the cap is the lot's
on-hand quantity minus the lot's units still in the owner's stock.
"""

from __future__ import annotations

import uuid
from decimal import Decimal
from uuid import UUID

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.domain.audit.models import AuditLog
from app.domain.stock.models import StockEntry
from app.domain.units.models import Unit, UnitEvent
from app.main import app
from tests._factories import (
    add_stock as _add_stock,
)
from tests._factories import (
    blank_stickers,
    signup_user,
)
from tests._factories import (
    create_part as _create_part,
)
from tests._factories import (
    create_project_with_bom as _create_project_with_bom,
)
from tests._factories import (
    create_storage as _create_storage,
)

# --- helpers -----------------------------------------------------------------


def _client() -> TestClient:
    c = TestClient(app)
    signup_user(c, email=f"u-{uuid.uuid4().hex[:8]}@x.com")
    # The labels are pre-printed blank stickers of this workspace.
    blank_stickers(c, [*CODES, SPARE_CODE])
    return c


@pytest.fixture
def c(db):
    return _client()


def _lot(c, part_id, qty, storage_id=None, **lot) -> str:
    body = {"part_id": part_id, "quantity": qty, "lot": {"name": "JLC batch", **lot}}
    if storage_id:
        body["storage_location_id"] = storage_id
    r = c.post("/api/stock/add", json=body)
    assert r.status_code == 200, r.text
    return r.json()["data"]["lot_id"]


def _intake(c, lot_id, codes, **extra):
    return c.post(f"/api/lots/{lot_id}/units", json={"codes": codes, **extra})


def _lot_qty(c, lot_id) -> Decimal:
    return Decimal(str(c.get(f"/api/lots/{lot_id}").json()["data"]["current_quantity"]))


def _ledger_rows(db, lot_id, op=None) -> int:
    stmt = select(func.count()).select_from(StockEntry).where(
        StockEntry.lot_id == UUID(lot_id)
    )
    if op:
        stmt = stmt.where(StockEntry.operation_type == op)
    return db.execute(stmt).scalar_one()


CODES = ["7K2M9QX4", "7K2M9QX5", "7K2M9QX6", "7K2M9QX7"]
SPARE_CODE = "ZZZZ1111"


# --- the intake itself ---------------------------------------------------------


def test_intake_creates_one_unit_per_code_and_writes_no_ledger_row(c, db):
    part = _create_part(c, "Board r2 assembled")
    shelf = _create_storage(c, "Shelf B")
    lot = _lot(c, part, 3, shelf)
    rows_before = _ledger_rows(db, lot)

    r = _intake(c, lot, ["7k2m-9qx4", "7K2M9QX5"], hw_revision="r2")
    assert r.status_code == 201, r.text
    data = r.json()["data"]
    assert [u["code"] for u in data["created"]] == CODES[:2]
    assert data["existing"] == []
    for u in data["created"]:
        assert u["source_lot_id"] == lot
        assert u["part_id"] == part
        assert u["kind"] == "board"
        assert u["state"] == "received"
        assert u["hw_revision"] == "r2"
        # The lot sits in one bin, so the units start there.
        assert u["storage_location_id"] == shelf
    assert data["summary"] == {
        "on_hand": 3,
        "units_in_stock": 2,
        "units_total": 2,
        "available": 1,
    }
    assert _ledger_rows(db, lot) == rows_before
    assert _lot_qty(c, lot) == 3
    # Every unit carries its `created` event; by-code finds each one.
    for u in data["created"]:
        events = c.get(f"/api/units/{u['id']}/events").json()["data"]
        assert [e["kind"] for e in events] == ["created"]
        assert c.get(f"/api/units/by-code/{u['code']}").json()["data"]["id"] == u["id"]


def test_lot_units_listing_reports_the_running_count(c):
    part = _create_part(c, "Board")
    lot = _lot(c, part, 4)
    _intake(c, lot, CODES[:1])
    r = c.get(f"/api/lots/{lot}/units")
    assert r.status_code == 200, r.text
    data = r.json()["data"]
    assert data["summary"]["available"] == 3
    assert [u["code"] for u in data["units"]] == CODES[:1]


def test_cannot_individualise_more_than_on_hand(c, db):
    part = _create_part(c, "Board")
    lot = _lot(c, part, 3)

    r = _intake(c, lot, CODES)
    assert r.status_code == 409, r.text
    assert r.json()["code"] == "unit.intake_exceeds_lot"
    assert r.json()["requested"] == 4
    assert r.json()["available"] == 3
    assert db.execute(select(func.count()).select_from(Unit)).scalar_one() == 0

    assert _intake(c, lot, CODES[:2]).status_code == 201
    r = _intake(c, lot, CODES[2:4])
    assert r.status_code == 409
    assert r.json()["available"] == 1
    assert _intake(c, lot, CODES[2:3]).status_code == 201
    r = _intake(c, lot, [SPARE_CODE])
    assert r.status_code == 409
    assert r.json()["available"] == 0


def test_direct_unit_create_respects_the_same_cap(c):
    part = _create_part(c, "Board")
    lot = _lot(c, part, 1)
    assert _intake(c, lot, CODES[:1]).status_code == 201
    r = c.post("/api/units", json={"part_id": part, "kind": "board", "source_lot_id": lot})
    assert r.status_code == 409, r.text
    assert r.json()["code"] == "unit.intake_exceeds_lot"


@pytest.mark.parametrize("start", ["place", "parent", "scrapped"])
def test_direct_create_outside_stock_respects_the_cap(c, db, start):
    """A unit created already out of stock still consumes an un-labelled piece.

    Every piece of the lot is labelled and on the shelf; a unit created at
    a place, inside a parent or scrapped must not take a piece that an
    in-stock unit already stands for.
    """
    part = _create_part(c, "Board")
    lot = _lot(c, part, 1)
    assert _intake(c, lot, CODES[:1]).status_code == 201
    body: dict = {"part_id": part, "kind": "board", "source_lot_id": lot}
    if start == "place":
        place = c.post("/api/places", json={"name": "ACME", "kind": "customer"})
        body["place_id"] = place.json()["data"]["id"]
    elif start == "parent":
        dev_part = _create_part(c, "Device")
        device = c.post("/api/units", json={"part_id": dev_part, "kind": "device"})
        body["parent_unit_id"] = device.json()["data"]["id"]
    else:
        body["state"] = "scrapped"
    r = c.post("/api/units", json=body)
    assert r.status_code == 409, r.text
    assert r.json()["code"] == "unit.intake_exceeds_lot"
    assert _lot_qty(c, lot) == 1
    assert _ledger_rows(db, lot, "unit_out") == 0


def test_install_takes_exactly_one_from_the_lot_and_return_restores_it(c, db):
    part = _create_part(c, "Board")
    dev_part = _create_part(c, "Device")
    shelf = _create_storage(c, "Shelf")
    lot = _lot(c, part, 3, shelf)
    boards = _intake(c, lot, CODES[:3]).json()["data"]["created"]
    device = c.post("/api/units", json={"part_id": dev_part, "kind": "device"}).json()["data"]

    r = c.post(f"/api/units/{device['id']}/install", json={"child_unit_id": boards[0]["id"]})
    assert r.status_code == 200, r.text
    assert _lot_qty(c, lot) == 2
    assert _ledger_rows(db, lot, "unit_out") == 1
    out_entry = r.json()["data"]["event"]["stock_entry_id"]
    assert out_entry is not None
    # All three still individualised: on hand 2, two in stock, nothing free.
    summary = c.get(f"/api/lots/{lot}/units").json()["data"]["summary"]
    assert summary == {"on_hand": 2, "units_in_stock": 2, "units_total": 3, "available": 0}
    assert _intake(c, lot, CODES[3:4]).status_code == 409

    r = c.post(
        f"/api/units/{device['id']}/remove",
        json={"child_unit_id": boards[0]["id"], "storage_location_id": shelf},
    )
    assert r.status_code == 200, r.text
    assert _lot_qty(c, lot) == 3
    assert _ledger_rows(db, lot, "unit_return") == 1
    summary = c.get(f"/api/lots/{lot}/units").json()["data"]["summary"]
    assert summary["available"] == 0 and summary["units_in_stock"] == 3


def test_scrapped_units_free_no_capacity_twice(c):
    """A scrapped unit took its 1 from the lot; the cap does not count it again."""
    part = _create_part(c, "Board")
    lot = _lot(c, part, 2)
    u = _intake(c, lot, CODES[:2]).json()["data"]["created"][0]
    assert c.post(f"/api/units/{u['id']}/state", json={"state": "scrapped"}).status_code == 200
    summary = c.get(f"/api/lots/{lot}/units").json()["data"]["summary"]
    assert summary == {"on_hand": 1, "units_in_stock": 1, "units_total": 2, "available": 0}


# --- codes ------------------------------------------------------------------------


def test_duplicate_codes_in_one_request_are_422(c, db):
    part = _create_part(c, "Board")
    lot = _lot(c, part, 5)
    r = _intake(c, lot, ["7K2M9QX4", "7k2m-9qx4"])
    assert r.status_code == 422, r.text
    assert r.json()["duplicates"] == ["7K2M9QX4"]
    assert db.execute(select(func.count()).select_from(Unit)).scalar_one() == 0


def test_codes_bound_elsewhere_are_409_and_nothing_is_written(c, db):
    part = _create_part(c, "Board")
    lot = _lot(c, part, 5)
    other = c.post("/api/units", json={"part_id": part, "kind": "board", "code": CODES[1]})
    assert other.status_code == 201
    r = _intake(c, lot, CODES[:3])
    assert r.status_code == 409, r.text
    assert r.json()["code"] == "unit.code_taken"
    assert r.json()["taken"] == [CODES[1]]
    assert db.execute(
        select(func.count()).select_from(Unit).where(Unit.source_lot_id == UUID(lot))
    ).scalar_one() == 0


def test_bad_code_is_422(c):
    part = _create_part(c, "Board")
    lot = _lot(c, part, 5)
    r = _intake(c, lot, ["UUUU-1234"])  # U is not Crockford
    assert r.status_code == 422, r.text


def test_a_code_that_is_not_a_blank_sticker_of_this_workspace_is_refused(c, db):
    """Labels are ASSIGNED from minted blanks; a made-up code, or another
    workspace's sticker, refuses the whole batch and writes nothing."""
    part = _create_part(c, "Board")
    lot = _lot(c, part, 5)
    other = _client()
    foreign = blank_stickers(other, ["QQQQ2222"])[0]
    r = _intake(c, lot, [CODES[0], "HHHH3333", foreign])
    assert r.status_code == 422, r.text
    assert r.json()["code"] == "unit.code_unknown"
    assert r.json()["unknown"] == ["HHHH3333", foreign]
    assert db.execute(select(func.count()).select_from(Unit)).scalar_one() == 0
    # The sticker that was blank is still blank.
    assert c.get(f"/api/codes/{CODES[0]}").json()["data"]["state"] == "unassigned"


def test_intake_assigns_the_blank_sticker_row(c, db):
    part = _create_part(c, "Board")
    lot = _lot(c, part, 2)
    unit = _intake(c, lot, CODES[:1]).json()["data"]["created"][0]
    got = c.get(f"/api/codes/{CODES[0]}").json()["data"]
    assert got["state"] == "assigned"
    assert got["entity_type"] == "unit"
    assert got["entity_id"] == unit["id"]


def test_retrying_a_batch_returns_existing_units_and_writes_nothing(c, db):
    part = _create_part(c, "Board")
    lot = _lot(c, part, 3)
    first = _intake(c, lot, CODES[:2]).json()["data"]["created"]
    audits = db.execute(select(func.count()).select_from(AuditLog)).scalar_one()
    events = db.execute(select(func.count()).select_from(UnitEvent)).scalar_one()

    r = _intake(c, lot, CODES[:2])
    assert r.status_code == 201, r.text
    assert r.json()["data"]["created"] == []
    assert [u["id"] for u in r.json()["data"]["existing"]] == [u["id"] for u in first]
    assert db.execute(select(func.count()).select_from(AuditLog)).scalar_one() == audits
    assert db.execute(select(func.count()).select_from(UnitEvent)).scalar_one() == events

    # A resumed batch: two already done, one new. Only the new one counts
    # against the cap (available is 1).
    r = _intake(c, lot, CODES[:3])
    assert r.status_code == 201, r.text
    assert [u["code"] for u in r.json()["data"]["created"]] == [CODES[2]]
    assert len(r.json()["data"]["existing"]) == 2


def test_intake_writes_one_audit_row_without_codes(c, db):
    part = _create_part(c, "Board")
    lot = _lot(c, part, 3)
    r = _intake(c, lot, CODES[:3])
    assert r.status_code == 201
    rows = list(
        db.execute(select(AuditLog).where(AuditLog.action == "unit.intake")).scalars()
    )
    assert len(rows) == 1
    assert set(map(str, rows[0].target_ids)) == {u["id"] for u in r.json()["data"]["created"]}
    assert "count=3" in rows[0].comment
    assert not any(code in rows[0].comment for code in CODES)


# --- provenance: order receive, build output ----------------------------------------


def test_order_receive_lot_carries_the_order_entry(c):
    part = _create_part(c, "JLC board r2 assembled")
    shelf = _create_storage(c, "Inbox")
    order = c.post(
        "/api/orders",
        json={"name": "JLC-0001", "entries": [{"part_id": part, "quantity_ordered": 5}]},
    ).json()["data"]
    entry = c.get(f"/api/orders/{order['id']}").json()["data"]["entries"][0]["id"]
    r = c.post(
        f"/api/orders/{order['id']}/receive",
        json={"lines": [{"order_entry_id": entry, "quantity": 5, "storage_location_id": shelf}]},
    )
    lot = r.json()["data"]["lots"][0]
    u = _intake(c, lot, CODES[:1]).json()["data"]["created"][0]
    assert u["source_order_entry_id"] == entry
    assert u["source_build_id"] is None
    assert u["storage_location_id"] == shelf


def test_build_output_lot_carries_the_build(c):
    sub = _create_part(c, "Finished board r2")
    p1 = _create_part(c, "JLC board r2 assembled")
    shelf = _create_storage(c, "Bench")
    _add_stock(c, p1, 10, shelf)
    proj = _create_project_with_bom(c, "Hand-finish", [{"part_id": p1, "quantity": 1}])
    c.patch(f"/api/projects/{proj}", json={"associated_subassembly_part_id": sub})
    bid = c.post("/api/builds", json={"name": "HF-1", "project_id": proj, "quantity": 2}).json()[
        "data"
    ]["id"]
    e1 = c.get(f"/api/projects/{proj}/entries").json()["data"][0]
    r = c.post(
        f"/api/builds/{bid}/consume",
        json={
            "lines": [
                {"project_entry_id": e1["id"], "part_id": p1, "quantity": 2,
                 "storage_location_id": shelf}
            ],
            "output_storage_location_id": shelf,
        },
    )
    assert r.status_code == 200, r.text
    lot = r.json()["data"]["output_lot_id"]
    r = _intake(c, lot, CODES[:2], state="assembled")
    assert r.status_code == 201, r.text
    for u in r.json()["data"]["created"]:
        assert u["source_build_id"] == bid
        assert u["part_id"] == sub
        assert u["state"] == "assembled"


# --- serialized lots (phase 9) ----------------------------------------------------------


def test_serialized_lot_gives_one_unit_with_the_vendor_serial(c):
    r = c.patch("/api/workspaces/current", json={"serial_tracking_enabled": True})
    assert r.status_code == 200, r.text
    part = c.post(
        "/api/parts", json={"name": "Modem", "part_type": "local", "serialized": True}
    ).json()["data"]["id"]
    lot = _lot(c, part, 1, serial_number="SN-0042")
    assert _intake(c, lot, CODES[:2]).status_code == 409
    r = _intake(c, lot, CODES[:1], kind="module")
    assert r.status_code == 201, r.text
    unit = c.get(f"/api/units/{r.json()['data']['created'][0]['id']}").json()["data"]
    assert unit["identifiers"] == [
        {"id": unit["identifiers"][0]["id"], "kind": "vendor_serial", "value": "SN-0042"}
    ]


# --- isolation --------------------------------------------------------------------------


def test_intake_is_workspace_isolated(db):
    a, b = _client(), _client()
    part = _create_part(a, "A board")
    lot = _lot(a, part, 3)
    a_shelf = _create_storage(a, "A shelf")
    b_part = _create_part(b, "B board")
    b_lot = _lot(b, b_part, 3)

    assert _intake(b, lot, CODES[:1]).status_code == 404
    assert b.get(f"/api/lots/{lot}/units").status_code == 404
    # B's own lot, A's storage location in the body.
    r = _intake(b, b_lot, CODES[:1], storage_location_id=a_shelf)
    assert r.status_code == 404, r.text
    assert db.execute(select(func.count()).select_from(Unit)).scalar_one() == 0

    # Codes are per workspace: the same pre-printed code may exist in each.
    assert _intake(a, lot, CODES[:1]).status_code == 201
    assert _intake(b, b_lot, CODES[:1]).status_code == 201
    assert [u["code"] for u in b.get(f"/api/lots/{b_lot}/units").json()["data"]["units"]] == [
        CODES[0]
    ]
