"""Workspace isolation for unit secrets and secret recipients (alembic 0101).

Workspace B, as owner of its own workspace, probes every route with
workspace A's ids: 404 everywhere, nothing in A changes, no ciphertext
leaks. Plus the WS001 triggers on ``unit_secrets`` and
``unit_secret_recipients``.
"""

from __future__ import annotations

import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select, text
from sqlalchemy.exc import DBAPIError

from app.domain.audit.models import AuditLog
from app.domain.units.secret_models import SecretRecipient, UnitSecret
from app.main import app
from tests._factories import signup_user
from tests.test_unit_secrets import age_recipient, armored


def _client() -> tuple[TestClient, str]:
    c = TestClient(app)
    ws = signup_user(c, email=f"s-{uuid.uuid4().hex[:8]}@x.com").json()["data"]["workspace_id"]
    return c, ws


def _side(c: TestClient, name: str) -> dict:
    recips = [
        c.post(
            "/api/secret-recipients", json={"name": f"{name}-{i}", "age_recipient": age_recipient()}
        ).json()["data"]["id"]
        for i in range(2)
    ]
    part = c.post("/api/parts", json={"name": name, "part_type": "local"}).json()["data"]["id"]
    unit = c.post("/api/units", json={"part_id": part, "kind": "board"}).json()["data"]
    ct = armored()
    r = c.post(
        f"/api/units/{unit['id']}/secrets",
        json={"kind": "mcu_key", "label": "", "ciphertext": ct, "recipient_ids": recips},
    )
    assert r.status_code == 201, r.text
    return {"recips": recips, "unit": unit, "secret": r.json()["data"]["id"], "ct": ct}


@pytest.fixture
def two(db):
    a, ws_a = _client()
    b, ws_b = _client()
    return {"a": a, "b": b, "ws_a": ws_a, "ws_b": ws_b, "A": _side(a, "A"), "B": _side(b, "B")}


def test_every_secret_route_is_404_across_workspaces(two, db):
    b, A, B = two["b"], two["A"], two["B"]
    uid, code, sid = A["unit"]["id"], A["unit"]["code"], A["secret"]
    body = {"kind": "mcu_key", "ciphertext": armored(), "recipient_ids": B["recips"]}
    probes = [
        ("get", f"/api/units/{uid}/secrets", None),
        ("get", f"/api/units/by-code/{code}/secrets", None),
        ("post", f"/api/units/{uid}/secrets", body),
        ("post", f"/api/units/by-code/{code}/secrets", body),
        ("get", f"/api/units/{uid}/secrets/{sid}/ciphertext", None),
        ("get", f"/api/units/by-code/{code}/secrets/{sid}/ciphertext", None),
        # B's own unit, A's secret id.
        ("get", f"/api/units/{B['unit']['id']}/secrets/{sid}/ciphertext", None),
        ("delete", f"/api/secret-recipients/{A['recips'][0]}", None),
    ]
    secrets_before = db.execute(select(func.count()).select_from(UnitSecret)).scalar_one()
    for method, path, payload in probes:
        kwargs = {"json": payload} if payload is not None else {}
        r = getattr(b, method)(path, **kwargs)
        assert r.status_code == 404, (method, path, r.status_code, r.text)
        assert A["ct"].split("\n")[1] not in r.text
    assert db.execute(select(func.count()).select_from(UnitSecret)).scalar_one() == secrets_before
    recipient = db.get(SecretRecipient, uuid.UUID(A["recips"][0]))
    db.refresh(recipient)
    assert recipient.archived_at is None
    fetched = db.execute(
        select(func.count()).select_from(AuditLog).where(AuditLog.action == "unit_secret.fetched")
    ).scalar_one()
    assert fetched == 0


def test_foreign_recipient_ids_are_404_and_lists_are_scoped(two):
    a, b, A, B = two["a"], two["b"], two["A"], two["B"]
    r = a.post(
        f"/api/units/{A['unit']['id']}/secrets",
        json={
            "kind": "other",
            "ciphertext": armored(),
            "recipient_ids": [A["recips"][0], B["recips"][0]],
        },
    )
    assert r.status_code == 404 and r.json()["code"] == "secret_recipient.not_found"
    assert {x["id"] for x in a.get("/api/secret-recipients").json()["data"]} == set(A["recips"])
    assert {x["id"] for x in b.get("/api/secret-recipients").json()["data"]} == set(B["recips"])
    # The same public key may be a recipient in both workspaces.
    shared = age_recipient()
    for c in (a, b):
        r = c.post("/api/secret-recipients", json={"name": "shared", "age_recipient": shared})
        assert r.status_code == 201, r.text


@pytest.mark.parametrize(
    ("table", "column"),
    [("unit_secrets", "unit_id"), ("unit_secret_recipients", "recipient_id")],
)
def test_triggers_refuse_foreign_refs(two, db, table, column):
    A, B = two["A"], two["B"]
    if table == "unit_secrets":
        sql = (
            "INSERT INTO unit_secrets (id, workspace_id, unit_id, kind, label, ciphertext, "
            "created_at) VALUES (:id, :ws, :ref, 'other', 'x', :ct, now())"
        )
        params = {"id": uuid.uuid4(), "ws": two["ws_a"], "ref": B["unit"]["id"], "ct": armored()}
    else:
        sql = (
            "INSERT INTO unit_secret_recipients (workspace_id, secret_id, recipient_id) "
            "VALUES (:ws, :sid, :ref)"
        )
        params = {"ws": two["ws_a"], "sid": A["secret"], "ref": B["recips"][0]}
    with pytest.raises(DBAPIError) as excinfo:
        with db.begin_nested():
            db.execute(text(sql), params)
    assert getattr(excinfo.value.orig, "sqlstate", None) == "WS001", column
