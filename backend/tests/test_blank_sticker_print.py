"""Printing blank sticker batches — `POST /api/codes/blank` with `print: true`,
`GET /api/codes/blank/batches`, `POST /api/codes/blank/{batch_id}/print`.

The glue between blank codes (migration 0097) and multi-across printing
(migration 0098): a batch is minted and queued in rows on the label kind's
roll template, can be re-printed, is held while another roll is loaded, and
stays inside its workspace.
"""

from __future__ import annotations

import uuid

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.domain.audit.models import AuditLog
from app.domain.printing import print_service
from app.domain.printing.models import LabelTemplate, PrintJob
from tests.test_label_media import BOARD, PRINTING, STICKER, _other_workspace_client
from tests.test_label_templates import BASE as TEMPLATES
from tests.test_label_templates import _member_client
from tests.test_print_service import dead_printer, stub_printer  # noqa: F401 - fixtures

BLANK = "/api/codes/blank"


def _actions(db: Session, action: str) -> list[AuditLog]:
    return list(db.execute(select(AuditLog).where(AuditLog.action == action)).scalars())


def _mint(client: TestClient, **body) -> dict:
    r = client.post(BLANK, json={"count": 7, "label_kind": "board", **body})
    assert r.status_code == 200, r.text
    return r.json()["data"]


def _queued_template(db: Session) -> LabelTemplate:
    (row,) = _actions(db, "label.codes_queued")
    return db.get(LabelTemplate, row.target_ids[0])


def _jobs(db: Session, data: dict) -> list[PrintJob]:
    return [db.get(PrintJob, uuid.UUID(job["id"])) for job in data["jobs"]]


# ---------------------------------------------------------------------------
# Mint + print
# ---------------------------------------------------------------------------


def test_mint_with_print_queues_board_rows_on_the_seeded_template(
    authed_client: TestClient, db: Session
):
    # No template seeded yet: the print path seeds the built-ins itself.
    data = _mint(authed_client, print=True)

    queued = data["print"]
    assert queued["rows"] == 2  # 7 codes, 6 across
    jobs = _jobs(db, queued)
    assert all(job.kind == "batch_blank" and job.media == "10x5x6" for job in jobs)
    printed = "".join(job.payload for job in jobs)
    assert all(f";{c['code']}\r\n" in printed for c in data["codes"])
    # Queued is not printed: printed_at waits for the printer.
    assert all(c["printed_at"] is None for c in data["codes"])
    assert [job.target_id.split() for job in jobs] == [
        [c["code"] for c in data["codes"][:6]],
        [c["code"] for c in data["codes"][6:]],
    ]

    template = _queued_template(db)
    assert template.name == "Board label 10x5, 6 across"
    assert len(_actions(db, "code.blank_minted")) == 1
    assert len(_actions(db, "label.codes_queued")) == 1
    assert len(_actions(db, "label_template.defaults_seeded")) == 1


def test_bag_kind_prints_one_sticker_per_row_on_the_bag_template(
    authed_client: TestClient, db: Session
):
    data = _mint(authed_client, label_kind="bag", count=3, print=True)
    jobs = _jobs(db, data["print"])
    assert len(jobs) == 3
    assert {job.media for job in jobs} == {"25x25x1"}
    template = _queued_template(db)
    assert template.name == "Bag sticker 25x25"


def test_mint_without_print_queues_nothing(authed_client: TestClient, db: Session):
    data = _mint(authed_client)
    assert data["print"] is None
    assert all(c["printed_at"] is None for c in data["codes"])
    assert db.execute(select(PrintJob)).first() is None


def test_explicit_template_id_wins(authed_client: TestClient, db: Session):
    seeded = {
        row["name"]: row
        for row in authed_client.post(f"{TEMPLATES}/defaults").json()["data"]
    }
    sticker = seeded["Bag sticker 25x25"]
    data = _mint(authed_client, count=2, print=True, template_id=sticker["id"])
    assert {job.media for job in _jobs(db, data["print"])} == {"25x25x1"}


def test_a_template_that_cannot_render_the_codes_mints_nothing(
    authed_client: TestClient, db: Session
):
    r = authed_client.post(
        TEMPLATES,
        json={
            "name": "Too small",
            "entity_type": "build",
            "width_mm": 10,
            "height_mm": 5,
            "elements": [{"kind": "datamatrix", "rows": 12, "cols": 12}],
        },
    )
    assert r.status_code == 201, r.text
    resp = authed_client.post(
        BLANK,
        json={
            "count": 2,
            "label_kind": "board",
            "print": True,
            "template_id": r.json()["data"]["id"],
        },
    )
    assert resp.status_code == 400, resp.text
    assert authed_client.get(BLANK).json()["data"] == []


def test_mint_with_print_is_admin_only_but_mint_alone_is_member(authed_client: TestClient):
    member = _member_client(authed_client, "member")
    assert member.post(BLANK, json={"count": 1, "label_kind": "bag"}).status_code == 200
    r = member.post(BLANK, json={"count": 1, "label_kind": "bag", "print": True})
    assert r.status_code == 403


def test_held_for_another_roll_shows_why(authed_client: TestClient):
    authed_client.put(f"{PRINTING}/media", json={"media": STICKER})
    data = _mint(authed_client, print=True)
    assert {job["error"] for job in data["print"]["jobs"]} == {"waiting for media 10x5x6"}
    authed_client.put(f"{PRINTING}/media", json={"media": BOARD})
    queue = authed_client.get(f"{PRINTING}/media").json()["data"]["queue"]
    assert queue == [{"media": "10x5x6", "queued": 2, "held": False}]


def _batch_row(client: TestClient, batch_id: str) -> dict:
    rows = client.get(f"{BLANK}/batches").json()["data"]
    return next(row for row in rows if row["batch_id"] == batch_id)


def test_printed_at_is_stamped_when_the_rows_print(
    authed_client: TestClient, db: Session, stub_printer  # noqa: F811
):
    data = _mint(authed_client, print=True)
    assert _batch_row(authed_client, data["batch_id"])["printed"] == 0

    assert print_service.dispatch_queued_batch(db) == 2

    row = _batch_row(authed_client, data["batch_id"])
    assert row["printed"] == 7
    assert row["last_printed_at"] is not None


def test_a_failed_print_leaves_the_batch_unprinted(
    authed_client: TestClient, db: Session, dead_printer  # noqa: F811
):
    data = _mint(authed_client, print=True)

    assert print_service.dispatch_queued_batch(db) == 0

    assert {job.status for job in _jobs(db, data["print"])} == {"failed"}
    row = _batch_row(authed_client, data["batch_id"])
    assert row["printed"] == 0
    assert row["last_printed_at"] is None


# ---------------------------------------------------------------------------
# Batch list + re-print
# ---------------------------------------------------------------------------


def test_batches_list_counts_printed_and_assigned(authed_client: TestClient):
    printed = _mint(authed_client, print=True)
    plain = _mint(authed_client, label_kind="bag", count=2)
    part = authed_client.post("/api/parts", json={"name": "R1"}).json()["data"]
    lot = authed_client.post(
        "/api/stock/add", json={"part_id": part["id"], "quantity": 1, "lot": {"name": "L"}}
    ).json()["data"]["lot_id"]
    code = plain["codes"][0]["code"]
    assert authed_client.post(
        f"/api/codes/{code}/assign", json={"entity_type": "lot", "entity_id": lot}
    ).status_code == 200

    rows = authed_client.get(f"{BLANK}/batches").json()["data"]
    by_id = {row["batch_id"]: row for row in rows}
    assert by_id[printed["batch_id"]]["total"] == 7
    assert by_id[printed["batch_id"]]["printed"] == 0  # queued, not printed yet
    assert by_id[printed["batch_id"]]["assigned"] == 0
    assert by_id[printed["batch_id"]]["label_kind"] == "board"
    assert by_id[plain["batch_id"]] | {"created_at": None} == {
        "batch_id": plain["batch_id"],
        "label_kind": "bag",
        "total": 2,
        "assigned": 1,
        "printed": 0,
        "created_at": None,
        "last_printed_at": None,
    }


def test_reprint_queues_again_with_a_fresh_key(authed_client: TestClient, db: Session):
    data = _mint(authed_client, print=True)
    first = authed_client.post(f"{BLANK}/{data['batch_id']}/print", json={})
    second = authed_client.post(f"{BLANK}/{data['batch_id']}/print", json={})
    assert first.status_code == 202, first.text
    assert first.json()["data"]["rows"] == 2
    ids = {j["id"] for j in first.json()["data"]["jobs"]} | {
        j["id"] for j in second.json()["data"]["jobs"]
    }
    assert len(ids) == 4
    assert len(_actions(db, "label.codes_queued")) == 3


def test_reprint_with_a_key_is_idempotent(authed_client: TestClient):
    data = _mint(authed_client)
    body = {"idempotency_key": "roll-jam-1"}
    first = authed_client.post(f"{BLANK}/{data['batch_id']}/print", json=body).json()["data"]
    again = authed_client.post(f"{BLANK}/{data['batch_id']}/print", json=body).json()["data"]
    assert [j["id"] for j in first["jobs"]] == [j["id"] for j in again["jobs"]]


def test_reprint_only_unassigned(authed_client: TestClient, db: Session):
    data = _mint(authed_client, label_kind="bag", count=3)
    part = authed_client.post("/api/parts", json={"name": "R1"}).json()["data"]
    lot = authed_client.post(
        "/api/stock/add", json={"part_id": part["id"], "quantity": 1, "lot": {"name": "L"}}
    ).json()["data"]["lot_id"]
    used = data["codes"][0]["code"]
    authed_client.post(f"/api/codes/{used}/assign", json={"entity_type": "lot", "entity_id": lot})

    r = authed_client.post(f"{BLANK}/{data['batch_id']}/print", json={"only_unassigned": True})
    assert r.status_code == 202, r.text
    payload = "".join(job.payload for job in _jobs(db, r.json()["data"]))
    assert used not in payload
    assert r.json()["data"]["rows"] == 2


def test_reprint_with_nothing_left_is_400(authed_client: TestClient):
    data = _mint(authed_client, label_kind="bag", count=1)
    part = authed_client.post("/api/parts", json={"name": "R1"}).json()["data"]
    lot = authed_client.post(
        "/api/stock/add", json={"part_id": part["id"], "quantity": 1, "lot": {"name": "L"}}
    ).json()["data"]["lot_id"]
    authed_client.post(
        f"/api/codes/{data['codes'][0]['code']}/assign",
        json={"entity_type": "lot", "entity_id": lot},
    )
    r = authed_client.post(f"{BLANK}/{data['batch_id']}/print", json={"only_unassigned": True})
    assert r.status_code == 400, r.text


def test_reprint_is_admin_only(authed_client: TestClient):
    data = _mint(authed_client)
    member = _member_client(authed_client, "member")
    assert member.post(f"{BLANK}/{data['batch_id']}/print", json={}).status_code == 403


def test_reprint_unknown_batch_is_404(authed_client: TestClient):
    r = authed_client.post(f"{BLANK}/{uuid.uuid4()}/print", json={})
    assert r.status_code == 404, r.text
    assert r.json()["code"] == "code.batch_not_found"


def test_reprint_rejects_unknown_fields(authed_client: TestClient):
    data = _mint(authed_client)
    r = authed_client.post(f"{BLANK}/{data['batch_id']}/print", json={"copies": 2})
    assert r.status_code == 422


# ---------------------------------------------------------------------------
# Workspace isolation
# ---------------------------------------------------------------------------


def test_another_workspace_cannot_see_or_print_my_batch(authed_client: TestClient):
    data = _mint(authed_client, print=True)
    other = _other_workspace_client()
    assert other.get(f"{BLANK}/batches").json()["data"] == []
    r = other.post(f"{BLANK}/{data['batch_id']}/print", json={})
    assert r.status_code == 404
    assert r.json()["code"] == "code.batch_not_found"


def test_another_workspaces_template_is_404_on_mint_print(authed_client: TestClient):
    seeded = authed_client.post(f"{TEMPLATES}/defaults").json()["data"]
    other = _other_workspace_client()
    r = other.post(
        BLANK,
        json={"count": 1, "label_kind": "bag", "print": True, "template_id": seeded[0]["id"]},
    )
    assert r.status_code == 404, r.text
    assert other.get(BLANK).json()["data"] == []
