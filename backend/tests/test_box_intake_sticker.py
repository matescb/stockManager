"""Box intake with a pre-printed blank sticker as the bag identity.

A bag with no distributor code gets a blank object-code sticker. Scanning
it in box intake (bare code or the label QR's URL) plus a part and a count
records ONE lot, bound to the sticker; scanning the sticker again finds
that lot.
"""
from __future__ import annotations

from sqlalchemy import select

from app.core.config import settings
from app.core.errors import ErrorCodes
from app.domain.audit.models import AuditLog
from tests._box_scan_helpers import bag_fields, bags, box, intake, part, raw_bag, signup_client


def _blank(c, count: int = 1) -> list[str]:
    r = c.post("/api/codes/blank", json={"count": count, "label_kind": "bag"})
    assert r.status_code == 200, r.text
    return [x["code"] for x in r.json()["data"]["codes"]]


def _resolve(c, box_id: str, **body) -> dict:
    r = c.post(f"/api/storage/{box_id}/scan/resolve", json=body)
    assert r.status_code == 200, r.text
    return r.json()["data"]


def _scan_url(code: str) -> str:
    return f"{(settings().APP_BASE_URL or '').rstrip('/')}/c/{code}"


def test_blank_sticker_resolves_as_blank_code():
    c = signup_client(provider=False)
    b = box(c, "Box A")
    (code,) = _blank(c)

    data = _resolve(c, b, code=code)

    assert data["status"] == "blank_code"
    assert data["code"]["state"] == "unassigned"
    assert data["code"]["label_kind"] == "bag"


def test_intake_with_blank_sticker_makes_one_lot_bound_to_the_code(db):
    c = signup_client(provider=False)
    b = box(c, "Box A")
    pid = part(c, "BAV99")
    (code,) = _blank(c)

    r = intake(c, b, code=_scan_url(code), part_id=pid, quantity=37)

    assert r.status_code == 200, r.text
    data = r.json()["data"]
    assert data["status"] == "added"
    assert data["code"] == code
    contents = bags(c, b)
    assert len(contents) == 1
    assert contents[0]["lot"]["id"] == data["lot_id"]
    assert contents[0]["lot"]["name"] == f"Bag {code}"
    assert contents[0]["quantity"] == 37
    resolved = c.get(f"/api/codes/{code}").json()["data"]
    assert resolved["entity_type"] == "lot"
    assert resolved["entity_id"] == data["lot_id"]
    audit = db.execute(
        select(AuditLog).where(AuditLog.action == "storage.intake.added")
    ).scalar_one()
    assert audit.comment == "qty 37, sticker"
    assert db.execute(
        select(AuditLog).where(AuditLog.action == "code.assigned")
    ).scalar_one_or_none() is None  # one audit row per intake, from the route


def test_rescanning_the_sticker_finds_the_bag():
    c = signup_client(provider=False)
    box_a, box_b = box(c, "Box A"), box(c, "Box B")
    pid = part(c, "BAV99")
    (code,) = _blank(c)
    lot_id = intake(c, box_a, code=code, part_id=pid, quantity=10).json()["data"]["lot_id"]

    here = _resolve(c, box_a, code=code)
    assert here["status"] == "bag_here"
    assert here["part"]["id"] == pid
    assert here["bag"]["lot_id"] == lot_id
    assert _resolve(c, box_b, code=_scan_url(code))["status"] == "bag_elsewhere"

    # Intake into box B moves the same bag (same lot) and recounts it.
    moved = intake(c, box_b, code=code, quantity=8)
    assert moved.status_code == 200, moved.text
    assert moved.json()["data"]["status"] == "moved"
    assert moved.json()["data"]["lot_id"] == lot_id
    assert bags(c, box_a) == []
    assert [(x["lot"]["id"], x["quantity"]) for x in bags(c, box_b)] == [(lot_id, 8)]


def test_empty_stickered_bag_is_refilled_in_its_own_lot():
    c = signup_client(provider=False)
    b = box(c, "Box A")
    pid = part(c, "BAV99")
    (code,) = _blank(c)
    lot_id = intake(c, b, code=code, part_id=pid, quantity=5).json()["data"]["lot_id"]
    audit = c.post(
        f"/api/storage/{b}/audit",
        json={"lines": [{"part_id": pid, "lot_id": lot_id, "action": "write_off"}]},
    )
    assert audit.status_code == 200, audit.text
    assert _resolve(c, b, code=code)["status"] == "existing_part"

    r = intake(c, b, code=code, quantity=12)

    assert r.status_code == 200, r.text
    assert r.json()["data"]["lot_id"] == lot_id
    assert [(x["lot"]["id"], x["quantity"]) for x in bags(c, b)] == [(lot_id, 12)]


def _bound_bag(c):
    box_a, box_b = box(c, "Box A"), box(c, "Box B")
    pid = part(c, "LM358")
    (code,) = _blank(c)
    lot_id = intake(c, box_a, code=code, part_id=pid, quantity=40).json()["data"]["lot_id"]
    return box_a, box_b, pid, code, lot_id


def test_assigning_a_sticker_someone_already_bound_is_a_409_and_writes_nothing():
    # The "Assign this sticker" page sends expect_blank: a colleague who
    # bound the sticker first must not have their bag moved and recounted.
    c = signup_client(provider=False)
    box_a, box_b, _pid, code, lot_id = _bound_bag(c)
    other = part(c, "NE555")

    r = intake(c, box_b, code=code, part_id=other, quantity=100, expect_blank=True)

    assert r.status_code == 409, r.text
    assert r.json()["code"] == ErrorCodes.CODE_ALREADY_ASSIGNED
    assert [(x["lot"]["id"], x["quantity"]) for x in bags(c, box_a)] == [(lot_id, 40)]
    assert bags(c, box_b) == []


def test_expect_blank_on_a_blank_sticker_assigns_it():
    c = signup_client(provider=False)
    b = box(c, "Box A")
    pid = part(c, "BAV99")
    (code,) = _blank(c)

    r = intake(c, b, code=code, part_id=pid, quantity=7, expect_blank=True)

    assert r.status_code == 200, r.text
    assert c.get(f"/api/codes/{code}").json()["data"]["entity_id"] == r.json()["data"]["lot_id"]


def test_expect_blank_without_a_code_is_rejected():
    c = signup_client(provider=False)
    b = box(c, "Box A")
    pid = part(c, "BAV99")

    r = intake(c, b, part_id=pid, quantity=7, expect_blank=True)

    assert r.status_code == 422, r.text


def test_bound_sticker_with_another_part_is_a_409_and_writes_nothing():
    c = signup_client(provider=False)
    box_a, box_b, _pid, code, lot_id = _bound_bag(c)
    other = part(c, "NE555")

    by_id = intake(c, box_b, code=code, part_id=other, quantity=100)
    by_mpn = intake(c, box_b, code=code, mpn="NE555", quantity=100)

    for r in (by_id, by_mpn):
        assert r.status_code == 409, r.text
        assert r.json()["code"] == ErrorCodes.CODE_ALREADY_ASSIGNED
    assert [(x["lot"]["id"], x["quantity"]) for x in bags(c, box_a)] == [(lot_id, 40)]
    assert bags(c, box_b) == []


def test_bound_sticker_with_its_own_part_still_finds_the_bag():
    c = signup_client(provider=False)
    box_a, box_b, pid, code, lot_id = _bound_bag(c)

    by_id = intake(c, box_b, code=code, part_id=pid, quantity=39)
    assert by_id.status_code == 200, by_id.text
    by_mpn = intake(c, box_a, code=code, mpn="lm358", quantity=38)
    assert by_mpn.status_code == 200, by_mpn.text

    assert [(x["lot"]["id"], x["quantity"]) for x in bags(c, box_a)] == [(lot_id, 38)]


def test_blank_sticker_without_a_part_is_rejected_and_stays_blank():
    c = signup_client(provider=False)
    b = box(c, "Box A")
    (code,) = _blank(c)

    r = intake(c, b, code=code, quantity=3)

    assert r.status_code == 422, r.text
    assert r.json()["code"] == ErrorCodes.BOX_SCAN_NO_PART
    assert c.get(f"/api/codes/{code}").json()["data"]["state"] == "unassigned"
    assert bags(c, b) == []


def test_sticker_naming_a_part_is_not_a_bag():
    c = signup_client(provider=False)
    b = box(c, "Box A")
    pid = part(c, "BAV99")
    code = c.post("/api/codes", json={"entity_type": "part", "entity_id": pid}).json()["data"][
        "code"
    ]

    assert _resolve(c, b, code=code)["status"] == "existing_part"
    r = intake(c, b, code=code, part_id=pid, quantity=1)
    assert r.status_code == 422, r.text
    assert r.json()["code"] == ErrorCodes.BOX_SCAN_CODE_NOT_BAG


def test_sticker_and_distributor_label_together_are_rejected():
    c = signup_client(provider=False)
    b = box(c, "Box A")
    pid = part(c, "BAV99")
    (code,) = _blank(c)

    r = intake(c, b, code=code, part_id=pid, quantity=1, **bag_fields(raw_bag("BAV99", 1)))

    assert r.status_code == 422, r.text


def test_other_workspaces_blank_sticker_reads_as_unknown():
    a = signup_client(provider=False)
    other = signup_client(provider=False)
    b = box(a, "Box A")
    pid = part(a, "BAV99")
    (foreign,) = _blank(other)

    assert _resolve(a, b, code=foreign)["status"] == "not_found"
    r = intake(a, b, code=foreign, part_id=pid, quantity=1)
    assert r.status_code == 404, r.text
    assert r.json()["code"] == ErrorCodes.CODE_NOT_FOUND
    assert other.get(f"/api/codes/{foreign}").json()["data"]["state"] == "unassigned"


def test_url_on_a_foreign_base_is_not_a_sticker():
    c = signup_client(provider=False)
    b = box(c, "Box A")
    (code,) = _blank(c)

    assert _resolve(c, b, code=f"https://elsewhere.example/c/{code}")["status"] == "not_found"
