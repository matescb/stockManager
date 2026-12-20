"""`GET /api/scan/resolve` — what a hand-scanner scan names, from any page.

Pins the precedence (object code, then a known bag, then an exact MPN), the
read-only contract and workspace isolation: something in another workspace
reads as `unknown`, exactly like something that does not exist.
"""
from __future__ import annotations

from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.core.config import settings
from app.domain.audit.models import AuditLog
from tests._box_scan_helpers import bag_fields, box, intake, part, raw_bag, signup_client


def _resolve(c: TestClient, **params) -> dict:
    r = c.get("/api/scan/resolve", params=params)
    assert r.status_code == 200, r.text
    return r.json()["data"]


def _mint(c: TestClient, entity_type: str, entity_id: str) -> str:
    r = c.post("/api/codes", json={"entity_type": entity_type, "entity_id": entity_id})
    assert r.status_code == 200, r.text
    return r.json()["data"]["code"]


def test_an_object_code_resolves_to_its_object_with_a_name():
    c = signup_client(provider=False)
    box_id = box(c, "Shelf A / Box 3")
    code = _mint(c, "storage_location", box_id)

    out = _resolve(c, code=code)

    assert out == {
        "kind": "object",
        "code": code,
        "entity_type": "storage_location",
        "entity_id": box_id,
        "name": "Shelf A / Box 3",
    }


def test_a_code_is_read_from_the_label_url_split_text_and_look_alike_letters():
    c = signup_client(provider=False)
    part_id = part(c, "LM358DR")
    code = _mint(c, "part", part_id)
    base = settings().APP_BASE_URL.rstrip("/")

    for scanned in (
        f"{base}/c/{code}",
        f"{code[:4]}-{code[4:]}",
        code.lower(),
        code.replace("1", "L").replace("0", "O"),
    ):
        out = _resolve(c, code=scanned)
        assert out["kind"] == "object", scanned
        assert out["entity_id"] == part_id, scanned


def test_a_label_url_of_another_site_is_not_a_code():
    c = signup_client(provider=False)
    code = _mint(c, "part", part(c, "LM358DR"))

    assert _resolve(c, code=f"https://elsewhere.example/c/{code}") == {"kind": "unknown"}


def test_a_blank_sticker_answers_blank_code():
    c = signup_client(provider=False)
    r = c.post("/api/codes/blank", json={"count": 1, "label_kind": "bag"})
    assert r.status_code == 200, r.text
    code = r.json()["data"]["codes"][0]["code"]

    assert _resolve(c, code=code) == {"kind": "blank_code", "code": code, "label_kind": "bag"}


def test_a_known_bag_resolves_to_the_lot_it_went_into():
    c = signup_client(provider=False)
    box_id = box(c, "Box 1")
    part_id = part(c, "RC0402FR-0710KL")
    raw = raw_bag("RC0402FR-0710KL", 100)
    fields = bag_fields(raw)
    assert intake(c, box_id, part_id=part_id, quantity=100, **fields).status_code == 200

    out = _resolve(c, bag_signature=fields["bag_signature"], mpn="RC0402FR-0710KL")

    assert out["kind"] == "bag"
    assert out["entity_type"] == "lot"
    assert out["entity_id"] == out["lot_id"]
    assert out["part"] == {"id": part_id, "name": "RC0402FR-0710KL", "mpn": "RC0402FR-0710KL"}


def test_an_unseen_bag_falls_back_to_its_part_number():
    c = signup_client(provider=False)
    part_id = part(c, "RC0402FR-0710KL")
    fields = bag_fields(raw_bag("RC0402FR-0710KL", 100))

    out = _resolve(c, bag_signature=fields["bag_signature"], mpn="RC0402FR-0710KL")

    assert out["kind"] == "part"
    assert out["entity_type"] == "part"
    assert out["entity_id"] == part_id


def test_a_code_wins_over_a_part_number_spelled_the_same():
    """A bare 8-character scan is ambiguous; the caller sends it as both."""
    c = signup_client(provider=False)
    box_id = box(c, "Box 1")
    code = _mint(c, "storage_location", box_id)
    part(c, code)  # a part whose MPN happens to equal the code

    assert _resolve(c, code=code, mpn=code)["entity_type"] == "storage_location"


def test_text_that_is_no_code_falls_through_to_the_part_number():
    c = signup_client(provider=False)
    part_id = part(c, "BC847B")

    out = _resolve(c, code="BC847B", mpn="BC847B")

    assert out["kind"] == "part"
    assert out["entity_id"] == part_id


def test_nothing_known_is_unknown_and_a_raw_bag_label_is_never_an_mpn():
    c = signup_client(provider=False)
    part(c, "LM358DR")

    assert _resolve(c, mpn="NOT-IN-LIBRARY") == {"kind": "unknown"}
    assert _resolve(c, mpn="[)>06 1PLM358DR") == {"kind": "unknown"}
    assert _resolve(c) == {"kind": "unknown"}


def test_an_archived_part_is_not_resolved():
    c = signup_client(provider=False)
    part_id = part(c, "LM358DR")
    assert c.post(f"/api/parts/{part_id}/archive").status_code == 200

    assert _resolve(c, mpn="LM358DR") == {"kind": "unknown"}


def test_another_workspace_reads_as_unknown():
    owner = signup_client(provider=False)
    box_id = box(owner, "Box 1")
    part_id = part(owner, "RC0402FR-0710KL")
    code = _mint(owner, "part", part_id)
    fields = bag_fields(raw_bag("RC0402FR-0710KL", 100))
    assert intake(owner, box_id, part_id=part_id, quantity=100, **fields).status_code == 200

    stranger = signup_client(provider=False)

    assert _resolve(stranger, code=code) == {"kind": "unknown"}
    assert _resolve(stranger, bag_signature=fields["bag_signature"]) == {"kind": "unknown"}
    assert _resolve(stranger, mpn="RC0402FR-0710KL") == {"kind": "unknown"}
    # ...and still resolves for its owner.
    assert _resolve(owner, code=code)["entity_id"] == part_id


def test_resolving_writes_nothing(db):
    c = signup_client(provider=False)
    code = _mint(c, "part", part(c, "LM358DR"))
    before = db.execute(select(func.count()).select_from(AuditLog)).scalar_one()

    _resolve(c, code=code, mpn="LM358DR")

    db.expire_all()
    assert db.execute(select(func.count()).select_from(AuditLog)).scalar_one() == before


def test_malformed_input_is_rejected_and_login_is_required():
    c = signup_client(provider=False)

    assert c.get("/api/scan/resolve", params={"bag_signature": "not-a-digest"}).status_code == 422
    assert c.get("/api/scan/resolve", params={"mpn": "x" * 201}).status_code == 422
    assert TestClient(c.app).get("/api/scan/resolve", params={"mpn": "LM358DR"}).status_code == 401
