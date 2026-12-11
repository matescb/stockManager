"""Who may reach the ONE shared physical printer — `PRINT_WORKSPACE_IDS`.

Signup is open and every signup owns a personal workspace, so `admin` on
your own workspace is not a reason to drive the operator's printer. Every
route that queues or sends a print job, and the `print-dispatch` sweep,
check the allow-list; a workspace may also only have so many rows waiting.
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import Settings, settings
from app.core.errors import ErrorCodes
from app.domain.codes.models import ObjectCode
from app.domain.printing import label_batch, print_service
from app.domain.printing.models import PrintJob
from tests.test_label_media import CODES, PRINTING, _board
from tests.test_label_templates import BASE as TEMPLATES
from tests.test_print_service import (  # noqa: F401 - fixtures
    _SAMPLE_JSCRIPT,
    _make_workspace,
    _queued_job,
    stub_printer,
)

BLANK = "/api/codes/blank"


@pytest.fixture()
def allow(monkeypatch: pytest.MonkeyPatch):
    def _set(value: str) -> None:
        monkeypatch.setattr(settings(), "PRINT_WORKSPACE_IDS", value, raising=False)

    return _set


def _ws_id(client: TestClient) -> str:
    return client.get("/api/workspaces/current").json()["data"]["id"]


def _assert_not_enabled(r) -> None:
    assert r.status_code == 403, r.text
    assert r.json()["code"] == ErrorCodes.PRINTING_NOT_ENABLED


def test_every_print_route_refuses_a_workspace_off_the_list(
    authed_client: TestClient, db: Session, allow
):
    board = _board(authed_client)
    minted = authed_client.post(BLANK, json={"count": 2, "label_kind": "bag"}).json()["data"]
    allow("")

    _assert_not_enabled(authed_client.post(
        f"{PRINTING}/print-codes",
        json={"template_id": board["id"], "codes": CODES, "idempotency_key": "k"},
    ))
    _assert_not_enabled(authed_client.post(f"{PRINTING}/sample-sheet", json={}))
    _assert_not_enabled(authed_client.post(f"{TEMPLATES}/{board['id']}/test-print", json={}))
    _assert_not_enabled(authed_client.post(f"{BLANK}/{minted['batch_id']}/print", json={}))
    _assert_not_enabled(
        authed_client.post(BLANK, json={"count": 3, "label_kind": "bag", "print": True})
    )

    assert db.execute(select(PrintJob)).first() is None
    # The refused mint-and-print minted nothing either.
    assert len(db.execute(select(ObjectCode)).scalars().all()) == 2


def test_a_listed_workspace_prints_and_another_does_not(
    authed_client: TestClient, allow
):
    board = _board(authed_client)
    body = {"template_id": board["id"], "codes": CODES[:1], "idempotency_key": "k"}

    allow("00000000-0000-0000-0000-000000000001")
    _assert_not_enabled(authed_client.post(f"{PRINTING}/print-codes", json=body))

    allow(f"00000000-0000-0000-0000-000000000001, {_ws_id(authed_client)}")
    assert authed_client.post(f"{PRINTING}/print-codes", json=body).status_code == 202


def test_dispatch_ships_only_listed_workspaces(db: Session, allow, stub_printer):  # noqa: F811
    listed, other = _make_workspace(db), _make_workspace(db)
    mine = _queued_job(
        db, listed, "a", kind=print_service.KIND_BATCH_BLANK, payload=_SAMPLE_JSCRIPT
    )
    theirs = _queued_job(
        db, other, "b", kind=print_service.KIND_BATCH_BLANK, payload=_SAMPLE_JSCRIPT
    )
    allow(str(listed))

    assert print_service.dispatch_queued_batch(db) == 1

    assert mine.status == print_service.STATUS_PRINTED
    assert theirs.status == print_service.STATUS_QUEUED
    # Handed straight to the batch sender, it is still not shipped.
    assert print_service.send_jscript_batch(db, [(theirs, _SAMPLE_JSCRIPT)]) == 0
    assert theirs.status == print_service.STATUS_QUEUED


def test_send_jscript_refuses_a_workspace_off_the_list(db: Session, allow):
    job = _queued_job(db, _make_workspace(db), "c")
    allow("")

    with pytest.raises(print_service.PrinterUnreachable):
        print_service.send_jscript(db, job, _SAMPLE_JSCRIPT)

    assert job.status == print_service.STATUS_FAILED


def test_a_full_print_queue_refuses_more_rows(
    authed_client: TestClient, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(label_batch, "MAX_QUEUED_ROWS_PER_WORKSPACE", 3)
    data = authed_client.post(
        BLANK, json={"count": 3, "label_kind": "bag", "print": True}
    ).json()["data"]
    assert data["print"]["rows"] == 3

    again = authed_client.post(f"{BLANK}/{data['batch_id']}/print", json={})
    assert again.status_code == 409, again.text
    assert again.json()["code"] == ErrorCodes.PRINTING_QUEUE_FULL

    # An idempotent replay adds no rows, so it still answers.
    board = _board(authed_client)
    body = {"template_id": board["id"], "codes": CODES[:1], "idempotency_key": "k"}
    monkeypatch.setattr(label_batch, "MAX_QUEUED_ROWS_PER_WORKSPACE", 4)
    assert authed_client.post(f"{PRINTING}/print-codes", json=body).status_code == 202
    assert authed_client.post(f"{PRINTING}/print-codes", json=body).status_code == 202


@pytest.mark.parametrize("value", ["*", "", " ", "00000000-0000-0000-0000-000000000001"])
def test_allow_list_setting_accepts(value: str):
    assert Settings(PRINT_WORKSPACE_IDS=value).PRINT_WORKSPACE_IDS == value.strip()


@pytest.mark.parametrize("value", ["all", "ws-1", "00000000-0000-0000-0000-000000000001,x"])
def test_allow_list_setting_rejects_a_malformed_value(value: str):
    with pytest.raises(ValidationError):
        Settings(PRINT_WORKSPACE_IDS=value)
