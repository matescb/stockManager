"""Two concurrent assigns of one blank code: exactly one wins.

Real sessions on real connections (`real_db`), so the second UPDATE
genuinely blocks on the first one's row lock and re-checks
`entity_id IS NULL` after it commits — the loser answers 409
`code.already_assigned`, and the code names the winner's object.
"""
from __future__ import annotations

import threading

import pytest
from fastapi.testclient import TestClient

from app.core.errors import ErrorCodes
from app.domain.codes import service as codes_service
from app.main import app
from tests._factories import create_part, signup_user

pytestmark = pytest.mark.real_db


def _clone(owner: TestClient) -> TestClient:
    cookie = next(iter(owner.cookies.jar))
    client = TestClient(app)
    client.cookies.set(cookie.name, cookie.value, domain=cookie.domain, path=cookie.path)
    return client


def test_second_concurrent_assign_loses_with_409(monkeypatch):
    owner = TestClient(app)
    signup_user(owner)
    r = owner.post("/api/codes/blank", json={"count": 1, "label_kind": "bag"})
    assert r.status_code == 200, r.text
    code = r.json()["data"]["codes"][0]["code"]
    part_ids = [create_part(owner, "Racer A"), create_part(owner, "Racer B")]

    # Both requests read the code as blank before either writes.
    original_resolve = codes_service.resolve
    barrier = threading.Barrier(2)

    def racing_resolve(db, *, ws, code):
        row = original_resolve(db, ws=ws, code=code)
        barrier.wait(timeout=10)
        return row

    monkeypatch.setattr(codes_service, "resolve", racing_resolve)
    results: list[tuple[int, dict, str]] = []

    def do_assign(part_id: str) -> None:
        response = _clone(owner).post(
            f"/api/codes/{code}/assign",
            json={"entity_type": "part", "entity_id": part_id},
        )
        results.append((response.status_code, response.json(), part_id))

    threads = [threading.Thread(target=do_assign, args=(pid,)) for pid in part_ids]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=20)

    assert sorted(status for status, _body, _pid in results) == [200, 409], results
    loser = next(body for status, body, _pid in results if status == 409)
    assert loser["code"] == ErrorCodes.CODE_ALREADY_ASSIGNED
    winner_part = next(pid for status, _body, pid in results if status == 200)

    monkeypatch.setattr(codes_service, "resolve", original_resolve)
    resolved = owner.get(f"/api/codes/{code}").json()["data"]
    assert resolved["entity_id"] == winner_part
