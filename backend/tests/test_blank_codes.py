"""Blank (unassigned) object codes — pre-printed stickers (migration 0097).

Covers the service (`mint_blank`, `assign`, `batch_codes`, `code_from_scan`),
the REST surface (`POST/GET /api/codes/blank`, `POST /api/codes/{code}/assign`,
`GET /api/codes/{code}` on a blank code), the audit rows, and workspace
isolation: another workspace's blank code reads as unknown everywhere.
"""
from __future__ import annotations

import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError

from app.core.config import settings
from app.core.errors import ErrorCodes
from app.domain.audit.models import AuditLog
from app.domain.codes import service as codes_service
from app.domain.codes.models import ObjectCode
from app.domain.codes.service import BLANK_MINT_MAX, CODE_LENGTH, code_from_scan
from app.domain.workspaces.models import Workspace
from app.main import app
from tests._factories import create_part
from tests.test_polymorphic_cleanup import _signup


def _client() -> tuple[TestClient, str]:
    c = TestClient(app)
    return c, _signup(c)


def _mint_blank(c: TestClient, count: int = 3, label_kind: str = "bag") -> dict:
    r = c.post("/api/codes/blank", json={"count": count, "label_kind": label_kind})
    assert r.status_code == 200, r.text
    return r.json()["data"]


def _lot(c: TestClient, part_id: str) -> str:
    r = c.post(
        "/api/stock/add",
        json={"part_id": part_id, "quantity": 1, "lot": {"name": "L1"}},
    )
    assert r.status_code == 200, r.text
    return r.json()["data"]["lot_id"]


def _assign(c: TestClient, code: str, entity_type: str, entity_id: str):
    return c.post(
        f"/api/codes/{code}/assign",
        json={"entity_type": entity_type, "entity_id": entity_id},
    )


# ---------------------------------------------------------------------------
# Service
# ---------------------------------------------------------------------------

def test_mint_blank_creates_one_batch_of_distinct_unassigned_codes(db):
    _c, ws_id = _client()
    ws = db.get(Workspace, uuid.UUID(ws_id))

    batch_id, rows = codes_service.mint_blank(
        db, ws=ws, count=25, label_kind="board", user=None
    )

    assert len(rows) == 25
    assert len({r.code for r in rows}) == 25
    assert all(r.batch_id == batch_id and r.label_kind == "board" for r in rows)
    assert all(r.entity_type is None and r.entity_id is None for r in rows)
    assert all(codes_service.code_state(r) == "unassigned" for r in rows)
    assert {r.code for r in codes_service.batch_codes(db, ws=ws, batch_id=batch_id)} == {
        r.code for r in rows
    }


def test_mint_blank_redraws_on_collision(db, monkeypatch):
    _c, ws_id = _client()
    ws = db.get(Workspace, uuid.UUID(ws_id))
    codes_service.mint_blank(db, ws=ws, count=1, label_kind="bag", user=None)
    taken = db.execute(
        select(ObjectCode.code).where(ObjectCode.workspace_id == ws.id)
    ).scalar_one()
    draws = iter([taken, taken, "FRESH001", "FRESH002"])
    monkeypatch.setattr(codes_service, "generate_code", lambda: next(draws))

    _batch, rows = codes_service.mint_blank(db, ws=ws, count=2, label_kind="bag", user=None)

    assert sorted(r.code for r in rows) == ["FRESH001", "FRESH002"]


def test_mint_blank_rejects_out_of_range_count(db):
    _c, ws_id = _client()
    ws = db.get(Workspace, uuid.UUID(ws_id))
    for count in (0, BLANK_MINT_MAX + 1):
        with pytest.raises(ValueError):
            codes_service.mint_blank(db, ws=ws, count=count, label_kind="bag", user=None)


def test_entity_pair_check_rejects_half_assigned_row(db):
    _c, ws_id = _client()
    with pytest.raises(IntegrityError), db.begin_nested():
        db.execute(
            text(
                "INSERT INTO object_codes (workspace_id, entity_type, code) "
                "VALUES (:ws, 'part', 'HALF0001')"
            ),
            {"ws": ws_id},
        )


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("ab12cd34", "AB12CD34"),
        ("  AB12-CD34\n", "AB12CD34"),
        ("{base}/c/AB12CD34", "AB12CD34"),
        ("{base}/c/ab12cd34/", "AB12CD34"),
        ("{base}/c/AB12CD34?x=1", "AB12CD34"),
        ("https://elsewhere.example/c/AB12CD34", None),
        ("{base}/parts/AB12CD34", None),
        ("[)>\x1e06\x1d1PLM358", None),
        ("", None),
        ("U" * 8, None),
    ],
)
def test_code_from_scan(raw, expected):
    base = (settings().APP_BASE_URL or "").rstrip("/")
    assert code_from_scan(raw.format(base=base)) == expected


# ---------------------------------------------------------------------------
# REST — mint, list, resolve
# ---------------------------------------------------------------------------

def test_post_blank_returns_batch_in_envelope_and_audits_count(db):
    c, ws_id = _client()

    r = c.post("/api/codes/blank", json={"count": 6, "label_kind": "board"})

    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"]["category"] == "ok"
    data = body["data"]
    assert data["label_kind"] == "board"
    assert len(data["codes"]) == 6
    code = data["codes"][0]
    assert len(code["code"]) == CODE_LENGTH
    assert code["state"] == "unassigned"
    assert code["entity_type"] is None and code["entity_id"] is None
    assert code["batch_id"] == data["batch_id"]
    row = db.execute(
        select(AuditLog).where(
            AuditLog.workspace_id == uuid.UUID(ws_id),
            AuditLog.action == "code.blank_minted",
        )
    ).scalar_one()
    assert row.target_ids == [uuid.UUID(data["batch_id"])]
    assert row.comment == "count=6, label_kind=board"


@pytest.mark.parametrize(
    "body",
    [
        {"count": 0, "label_kind": "bag"},
        {"count": BLANK_MINT_MAX + 1, "label_kind": "bag"},
        {"count": 1, "label_kind": "spaceship"},
        {"count": 1},
        {"count": 1, "label_kind": "bag", "extra": 1},
    ],
)
def test_post_blank_validates_body(db, body):
    c, _ws = _client()
    assert c.post("/api/codes/blank", json=body).status_code == 422


def test_get_blank_filters_by_batch_and_state(db):
    c, _ws = _client()
    first = _mint_blank(c, count=2)
    second = _mint_blank(c, count=3, label_kind="board")
    part_id = create_part(c, "Sticker part")
    assert _assign(c, first["codes"][0]["code"], "part", part_id).status_code == 200

    def listed(**params) -> list[dict]:
        r = c.get("/api/codes/blank", params=params)
        assert r.status_code == 200, r.text
        return r.json()["data"]

    assert len(listed()) == 5
    assert {x["code"] for x in listed(batch_id=second["batch_id"])} == {
        x["code"] for x in second["codes"]
    }
    assert [x["code"] for x in listed(batch_id=first["batch_id"], state="assigned")] == [
        first["codes"][0]["code"]
    ]
    assert len(listed(state="unassigned")) == 4
    assert c.get("/api/codes/blank", params={"state": "bogus"}).status_code == 422


def test_resolve_blank_code_reports_unassigned_state(db):
    c, _ws = _client()
    batch = _mint_blank(c, count=1, label_kind="bag")
    code = batch["codes"][0]["code"]

    r = c.get(f"/api/codes/{code.lower()}")

    assert r.status_code == 200, r.text
    data = r.json()["data"]
    assert data["state"] == "unassigned"
    assert data["label_kind"] == "bag"
    assert data["batch_id"] == batch["batch_id"]
    assert data["entity_type"] is None


# ---------------------------------------------------------------------------
# REST — assign
# ---------------------------------------------------------------------------

def test_assign_binds_code_once_and_audits(db):
    c, ws_id = _client()
    code = _mint_blank(c, count=1)["codes"][0]["code"]
    lot_id = _lot(c, create_part(c, "Bagged"))

    r = _assign(c, code, "lot", lot_id)

    assert r.status_code == 200, r.text
    data = r.json()["data"]
    assert data["state"] == "assigned"
    assert data["entity_type"] == "lot" and data["entity_id"] == lot_id
    assert data["assigned_at"] is not None
    resolved = c.get(f"/api/codes/{code}").json()["data"]
    assert resolved["entity_id"] == lot_id
    # One code per object: minting for the lot now returns the sticker's code.
    minted = c.post("/api/codes", json={"entity_type": "lot", "entity_id": lot_id})
    assert minted.json()["data"]["code"] == code
    row = db.execute(
        select(ObjectCode).where(ObjectCode.workspace_id == uuid.UUID(ws_id))
    ).scalar_one()
    assert row.assigned_by is not None
    audit = db.execute(
        select(AuditLog).where(AuditLog.action == "code.assigned")
    ).scalar_one()
    assert audit.target_ids == [row.id, uuid.UUID(lot_id)]
    assert audit.comment == "entity_type=lot"


def test_assign_already_assigned_code_is_409(db):
    c, _ws = _client()
    code = _mint_blank(c, count=1)["codes"][0]["code"]
    part_a = create_part(c, "A")
    part_b = create_part(c, "B")
    assert _assign(c, code, "part", part_a).status_code == 200

    r = _assign(c, code, "part", part_b)

    assert r.status_code == 409, r.text
    assert r.json()["code"] == ErrorCodes.CODE_ALREADY_ASSIGNED


def test_assign_to_object_that_has_a_code_is_409_with_existing_code(db):
    c, _ws = _client()
    code = _mint_blank(c, count=1)["codes"][0]["code"]
    part_id = create_part(c, "Labelled")
    existing = c.post("/api/codes", json={"entity_type": "part", "entity_id": part_id})
    existing_code = existing.json()["data"]["code"]

    r = _assign(c, code, "part", part_id)

    assert r.status_code == 409, r.text
    assert r.json()["code"] == ErrorCodes.CODE_ENTITY_HAS_CODE
    assert r.json()["existing_code"] == existing_code
    assert c.get(f"/api/codes/{code}").json()["data"]["state"] == "unassigned"


def test_assign_unknown_code_or_entity_is_404(db):
    c, _ws = _client()
    code = _mint_blank(c, count=1)["codes"][0]["code"]
    part_id = create_part(c, "Real")

    assert _assign(c, "ZZZZZZZZ", "part", part_id).status_code == 404
    assert _assign(c, code, "part", str(uuid.uuid4())).status_code == 404
    assert _assign(c, code, "project", part_id).status_code == 422
    assert c.get(f"/api/codes/{code}").json()["data"]["state"] == "unassigned"


# ---------------------------------------------------------------------------
# Workspace isolation
# ---------------------------------------------------------------------------

def test_other_workspaces_blank_code_reads_as_unknown(db):
    a, _ws_a = _client()
    b, _ws_b = _client()
    batch = _mint_blank(a, count=2)
    code = batch["codes"][0]["code"]
    part_b = create_part(b, "B's part")

    r = b.get(f"/api/codes/{code}")
    assert r.status_code == 404
    assert r.json()["code"] == ErrorCodes.CODE_NOT_FOUND
    assigned = _assign(b, code, "part", part_b)
    assert assigned.status_code == 404
    assert assigned.json()["code"] == ErrorCodes.CODE_NOT_FOUND
    assert b.get("/api/codes/blank").json()["data"] == []
    assert b.get("/api/codes/blank", params={"batch_id": batch["batch_id"]}).json()["data"] == []
    assert a.get(f"/api/codes/{code}").json()["data"]["state"] == "unassigned"


def test_assign_rejects_other_workspaces_entity(db):
    a, _ws_a = _client()
    b, _ws_b = _client()
    code = _mint_blank(b, count=1)["codes"][0]["code"]
    part_a = create_part(a, "A's part")

    r = _assign(b, code, "part", part_a)

    assert r.status_code == 404, r.text
    assert b.get(f"/api/codes/{code}").json()["data"]["state"] == "unassigned"


def test_batch_codes_is_workspace_scoped(db):
    a, ws_a = _client()
    _b, ws_b = _client()
    batch_id = uuid.UUID(_mint_blank(a, count=2)["batch_id"])

    ws_other = db.get(Workspace, uuid.UUID(ws_b))
    assert codes_service.batch_codes(db, ws=ws_other, batch_id=batch_id) == []
    ws_own = db.get(Workspace, uuid.UUID(ws_a))
    assert len(codes_service.batch_codes(db, ws=ws_own, batch_id=batch_id)) == 2


def test_mark_printed_stamps_only_own_workspace(db):
    a, ws_a = _client()
    b, ws_b = _client()
    codes_a = _mint_blank(a, count=1)["codes"]
    ws_own = db.get(Workspace, uuid.UUID(ws_a))
    ws_other = db.get(Workspace, uuid.UUID(ws_b))
    ids = [r.id for r in codes_service.batch_codes(
        db, ws=ws_own, batch_id=uuid.UUID(codes_a[0]["batch_id"])
    )]

    assert codes_service.mark_printed(db, ws=ws_other, code_ids=ids) == 0
    assert codes_service.mark_printed(db, ws=ws_own, code_ids=ids) == 1
    db.expire_all()
    assert a.get(f"/api/codes/{codes_a[0]['code']}").json()["data"]["printed_at"] is not None
