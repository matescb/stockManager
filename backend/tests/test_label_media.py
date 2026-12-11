"""Loaded-media guard, code-list batches, the DataMatrix sample row — DB + API.

The printer holds one roll. A job rendered for another roll must stay
`queued` with a visible reason and go out once the owner switches the
setting; with no setting, everything prints as before. Covers the service
(`send_jscript`, `dispatch_queued_batch`), the routes under `/api/printing`,
the held `test-print`, and workspace isolation of all of it.
"""

from __future__ import annotations

import uuid

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.domain.audit.models import AuditLog
from app.domain.printing import print_service
from app.domain.printing.models import PrintJob
from app.domain.workspaces.models import Workspace
from app.main import app
from tests._factories import signup_user
from tests.test_label_templates import BASE as TEMPLATES
from tests.test_label_templates import _member_client
from tests.test_print_service import _SAMPLE_JSCRIPT, _make_workspace, _wait_received
from tests.test_print_service import stub_printer as _stub_printer

stub_printer = _stub_printer

PRINTING = "/api/printing"
BOARD = {"width_mm": 10, "height_mm": 5, "columns": 6}
STICKER = {"width_mm": 25, "height_mm": 25, "columns": 1}
CODES = ["AB3Q7K2M", "CD4R8M3N", "EF5S9N4P", "GH6T0P5Q", "JK7V1Q6R", "MN8W2R7S", "PQ9X3S8T"]


def _set_loaded(db: Session, ws_id: uuid.UUID, key: str | None) -> None:
    db.get(Workspace, ws_id).loaded_label_media = key
    db.flush()


def _batch_job(db: Session, ws_id: uuid.UUID, key: str, media: str | None) -> PrintJob:
    job, _ = print_service.get_or_create_job(
        db,
        workspace_id=ws_id,
        idempotency_key=key,
        kind=print_service.KIND_BATCH_BLANK,
        payload=_SAMPLE_JSCRIPT,
        media=media,
    )
    return job


def _seeded_templates(client: TestClient) -> dict[str, dict]:
    r = client.post(f"{TEMPLATES}/defaults")
    assert r.status_code == 200, r.text
    return {row["name"]: row for row in r.json()["data"]}


def _board(client: TestClient) -> dict:
    return _seeded_templates(client)["Board label 10x5, 6 across"]


def _actions(db: Session, action: str) -> list[AuditLog]:
    return list(db.execute(select(AuditLog).where(AuditLog.action == action)).scalars())


# ---------------------------------------------------------------------------
# Service: the guard on the dispatch path and the immediate path
# ---------------------------------------------------------------------------


def test_dispatch_holds_a_job_for_another_roll_then_ships_it(db: Session, stub_printer):
    ws = _make_workspace(db)
    _set_loaded(db, ws, "25x25x1")
    job = _batch_job(db, ws, "held-1", "10x5x6")

    assert print_service.dispatch_queued_batch(db, workspace_id=ws) == 0
    db.refresh(job)
    assert job.status == print_service.STATUS_QUEUED
    assert job.error == "waiting for media 10x5x6"
    assert stub_printer.job_connections == 0

    _set_loaded(db, ws, "10x5x6")
    assert print_service.dispatch_queued_batch(db, workspace_id=ws) == 1
    db.refresh(job)
    assert job.status == print_service.STATUS_PRINTED
    assert job.error is None


def test_no_loaded_media_setting_prints_as_today(db: Session, stub_printer):
    ws = _make_workspace(db)
    job = _batch_job(db, ws, "free-1", "10x5x6")
    assert print_service.dispatch_queued_batch(db, workspace_id=ws) == 1
    assert job.status == print_service.STATUS_PRINTED


def test_a_job_without_media_is_never_held(db: Session, stub_printer):
    ws = _make_workspace(db)
    _set_loaded(db, ws, "25x25x1")
    job = _batch_job(db, ws, "legacy-1", None)
    assert print_service.dispatch_queued_batch(db, workspace_id=ws) == 1
    assert job.status == print_service.STATUS_PRINTED


def test_held_jobs_do_not_starve_the_dispatch_budget(db: Session, stub_printer):
    ws = _make_workspace(db)
    _set_loaded(db, ws, "25x25x1")
    for i in range(3):
        _batch_job(db, ws, f"held-{i}", "10x5x6")
    ready = _batch_job(db, ws, "ready", "25x25x1")
    assert print_service.dispatch_queued_batch(db, workspace_id=ws, max_jobs=1) == 1
    assert ready.status == print_service.STATUS_PRINTED


def test_send_jscript_holds_instead_of_printing(db: Session, stub_printer):
    ws = _make_workspace(db)
    _set_loaded(db, ws, "25x25x1")
    job, _ = print_service.get_or_create_job(
        db,
        workspace_id=ws,
        idempotency_key="now-1",
        kind=print_service.KIND_ON_DEMAND,
        media="10x5x6",
    )
    result = print_service.send_jscript(db, job, _SAMPLE_JSCRIPT)
    assert result.status == print_service.STATUS_QUEUED
    assert result.error == "waiting for media 10x5x6"
    assert result.payload == _SAMPLE_JSCRIPT
    assert stub_printer.job_connections == 0

    # The held on-demand job is the dispatcher's once the roll matches.
    _set_loaded(db, ws, "10x5x6")
    assert print_service.dispatch_queued_batch(db, workspace_id=ws) == 1
    assert job.status == print_service.STATUS_PRINTED
    assert b"S l1;0,0,68,71,104" in _wait_received(stub_printer)


def test_another_workspaces_roll_never_holds_mine(db: Session, stub_printer):
    ws_a = _make_workspace(db)
    ws_b = _make_workspace(db)
    _set_loaded(db, ws_b, "25x25x1")
    job_a = _batch_job(db, ws_a, "a-1", "10x5x6")
    job_b = _batch_job(db, ws_b, "b-1", "10x5x6")

    assert print_service.dispatch_queued_batch(db) == 1  # cross-workspace sweep
    assert job_a.status == print_service.STATUS_PRINTED
    db.refresh(job_b)
    assert job_b.status == print_service.STATUS_QUEUED
    assert job_b.error == "waiting for media 10x5x6"


# ---------------------------------------------------------------------------
# GET / PUT /api/printing/media
# ---------------------------------------------------------------------------


def test_media_setting_roundtrip_and_audit(authed_client: TestClient, db: Session):
    r = authed_client.get(f"{PRINTING}/media")
    assert r.status_code == 200, r.text
    assert r.json()["data"] == {"loaded": None, "queue": []}

    r = authed_client.put(f"{PRINTING}/media", json={"media": BOARD})
    assert r.status_code == 200, r.text
    loaded = r.json()["data"]["loaded"]
    assert loaded == {"width_mm": 10.0, "height_mm": 5.0, "columns": 6, "key": "10x5x6"}
    # Same value again: no second audit row.
    authed_client.put(f"{PRINTING}/media", json={"media": BOARD})
    assert len(_actions(db, "printing.media_changed")) == 1

    r = authed_client.put(f"{PRINTING}/media", json={"media": None})
    assert r.json()["data"]["loaded"] is None
    rows = _actions(db, "printing.media_changed")
    assert [row.comment for row in rows] == [
        "media=10x5x6 previous=none",
        "media=none previous=10x5x6",
    ]


def test_media_put_is_admin_only(authed_client: TestClient):
    member = _member_client(authed_client, "member")
    assert member.get(f"{PRINTING}/media").status_code == 200
    assert member.put(f"{PRINTING}/media", json={"media": BOARD}).status_code == 403


def test_media_put_validates_the_shape(authed_client: TestClient):
    bad = {"width_mm": 0, "height_mm": 5, "columns": 6}
    assert authed_client.put(f"{PRINTING}/media", json={"media": bad}).status_code == 422
    too_many = {**BOARD, "columns": 13}
    assert authed_client.put(f"{PRINTING}/media", json={"media": too_many}).status_code == 422


# ---------------------------------------------------------------------------
# POST /api/printing/print-codes
# ---------------------------------------------------------------------------


def test_print_codes_queues_rows_of_six(authed_client: TestClient, db: Session):
    board = _board(authed_client)
    r = authed_client.post(
        f"{PRINTING}/print-codes",
        json={"template_id": board["id"], "codes": CODES, "idempotency_key": "batch-1"},
    )
    assert r.status_code == 202, r.text
    data = r.json()["data"]
    assert data["rows"] == 2
    assert all(job["status"] == "queued" and job["media"] == "10x5x6" for job in data["jobs"])

    jobs = [db.get(PrintJob, uuid.UUID(job["id"])) for job in data["jobs"]]
    assert all(job.kind == "batch_blank" for job in jobs)
    assert jobs[0].payload.count("DATAMATRIX+ROWS14+COLS14") == 6
    assert jobs[1].payload.count("DATAMATRIX+ROWS14+COLS14") == 1
    assert ";PQ9X3S8T\r\n" in jobs[1].payload
    assert len(_actions(db, "label.codes_queued")) == 1


def test_print_codes_is_idempotent_per_key(authed_client: TestClient, db: Session):
    board = _board(authed_client)
    body = {"template_id": board["id"], "codes": CODES[:3], "idempotency_key": "batch-2"}
    first = authed_client.post(f"{PRINTING}/print-codes", json=body).json()["data"]
    second = authed_client.post(f"{PRINTING}/print-codes", json=body).json()["data"]
    assert [j["id"] for j in first["jobs"]] == [j["id"] for j in second["jobs"]]
    assert len(_actions(db, "label.codes_queued")) == 1


def test_print_codes_normalises_and_refuses_bad_lists(authed_client: TestClient):
    board = _board(authed_client)

    def post(codes: list[str]):
        return authed_client.post(
            f"{PRINTING}/print-codes",
            json={"template_id": board["id"], "codes": codes, "idempotency_key": uuid.uuid4().hex},
        )

    # Lower-case + hyphen + Crockford alias (O -> 0) are accepted.
    assert post(["ab3q-7k2m", "GH6TOP5Q"]).status_code == 202
    assert post(["AB3Q7K2M", "ab3q7k2m"]).status_code == 400  # duplicate after normalising
    assert post(["NOT;A\r\nCODE"]).status_code == 400
    assert post(["U" * 8]).status_code == 400  # U is not Crockford
    assert post([]).status_code == 422


def test_print_codes_refuses_a_datamatrix_too_small_for_the_code(authed_client: TestClient):
    r = authed_client.post(
        TEMPLATES,
        json={
            "name": "Too small",
            "entity_type": "build",
            "width_mm": 10,
            "height_mm": 5,
            "columns": 6,
            "column_pitch_mm": 12,
            "elements": [{"kind": "datamatrix", "rows": 12, "cols": 12}],
        },
    )
    assert r.status_code == 201, r.text
    assert r.json()["data"]["media"] == "10x5x6"
    resp = authed_client.post(
        f"{PRINTING}/print-codes",
        json={"template_id": r.json()["data"]["id"], "codes": CODES[:1], "idempotency_key": "k"},
    )
    assert resp.status_code == 400, resp.text


def test_print_codes_with_another_roll_loaded_is_queued_and_shows_why(
    authed_client: TestClient,
):
    board = _board(authed_client)
    authed_client.put(f"{PRINTING}/media", json={"media": STICKER})
    r = authed_client.post(
        f"{PRINTING}/print-codes",
        json={"template_id": board["id"], "codes": CODES[:2], "idempotency_key": "held"},
    )
    assert r.status_code == 202, r.text
    assert r.json()["data"]["jobs"][0]["error"] == "waiting for media 10x5x6"

    queue = authed_client.get(f"{PRINTING}/media").json()["data"]["queue"]
    assert queue == [{"media": "10x5x6", "queued": 1, "held": True}]


def test_print_codes_is_admin_only(authed_client: TestClient):
    board = _board(authed_client)
    member = _member_client(authed_client, "member")
    r = member.post(
        f"{PRINTING}/print-codes",
        json={"template_id": board["id"], "codes": CODES[:1], "idempotency_key": "m"},
    )
    assert r.status_code == 403


def test_invalid_datamatrix_size_is_refused_on_template_write(authed_client: TestClient):
    r = authed_client.post(
        TEMPLATES,
        json={
            "name": "Bad size",
            "entity_type": "build",
            "elements": [{"kind": "datamatrix", "rows": 13, "cols": 13}],
        },
    )
    assert r.status_code == 400, r.text


# ---------------------------------------------------------------------------
# POST /api/printing/sample-sheet
# ---------------------------------------------------------------------------


def test_sample_sheet_queues_one_row_of_variants(authed_client: TestClient, db: Session):
    _seeded_templates(authed_client)
    r = authed_client.post(f"{PRINTING}/sample-sheet", json={"code": "AB3Q7K2M"})
    assert r.status_code == 202, r.text
    data = r.json()["data"]
    assert data["rows"] == 1
    payload = db.get(PrintJob, uuid.UUID(data["jobs"][0]["id"])).payload
    assert payload.count(";AB3Q7K2M\r\n") == 5
    for option in ("+ROWS14+COLS14", "+ROWS16+COLS16", "+ROWS8+COLS32"):
        assert f"DATAMATRIX{option}" in payload
    assert ";12x12 n/a\r\n" in payload
    assert len(_actions(db, "label.sample_queued")) == 1


def test_sample_sheet_without_the_board_template_is_404(authed_client: TestClient):
    r = authed_client.post(f"{PRINTING}/sample-sheet", json={})
    assert r.status_code == 404, r.text


# ---------------------------------------------------------------------------
# test-print through the guard
# ---------------------------------------------------------------------------


def test_test_print_on_the_wrong_roll_is_held_not_printed(
    authed_client: TestClient, db: Session, stub_printer
):
    board = _board(authed_client)
    authed_client.put(f"{PRINTING}/media", json={"media": STICKER})

    r = authed_client.post(f"{TEMPLATES}/{board['id']}/test-print", json={})
    assert r.status_code == 202, r.text
    data = r.json()["data"]
    assert data["status"] == "queued"
    assert data["reason"] == "waiting for media 10x5x6"
    assert stub_printer.job_connections == 0
    assert len(_actions(db, "label_template.test_print_held")) == 1


def test_test_print_on_the_right_roll_prints(authed_client: TestClient, stub_printer):
    board = _board(authed_client)
    authed_client.put(f"{PRINTING}/media", json={"media": BOARD})
    r = authed_client.post(f"{TEMPLATES}/{board['id']}/test-print", json={})
    assert r.status_code == 200, r.text
    assert r.json()["data"]["status"] == "printed"


# ---------------------------------------------------------------------------
# Workspace isolation
# ---------------------------------------------------------------------------


def _other_workspace_client() -> TestClient:
    client = TestClient(app)
    signup_user(client)
    return client


def test_print_codes_on_a_foreign_template_is_404(authed_client: TestClient):
    board = _board(authed_client)
    other = _other_workspace_client()
    r = other.post(
        f"{PRINTING}/print-codes",
        json={"template_id": board["id"], "codes": CODES[:1], "idempotency_key": "x"},
    )
    assert r.status_code == 404, r.text
    r = other.post(f"{PRINTING}/sample-sheet", json={"template_id": board["id"]})
    assert r.status_code == 404, r.text


def test_media_setting_and_queue_are_per_workspace(authed_client: TestClient):
    board = _board(authed_client)
    authed_client.post(
        f"{PRINTING}/print-codes",
        json={"template_id": board["id"], "codes": CODES[:1], "idempotency_key": "iso"},
    )
    authed_client.put(f"{PRINTING}/media", json={"media": BOARD})

    other = _other_workspace_client()
    state = other.get(f"{PRINTING}/media").json()["data"]
    assert state == {"loaded": None, "queue": []}
