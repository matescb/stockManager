"""Append-only unit tables still honour ON DELETE SET NULL (migrations 0099/0101/0102).

``unit_events``, ``unit_secrets`` and ``unit_abcl_snapshots`` refuse
UPDATEs, but their actor columns reference users / api tokens / stock
entries ON DELETE SET NULL. Postgres carries that out as an UPDATE, so the
triggers must let exactly that through — otherwise anyone who ever
recorded a unit event, stored a secret or took a snapshot (or a token
they used) can no longer be deleted. A direct UPDATE that blanks the same
columns is still refused.
"""

from __future__ import annotations

from uuid import UUID

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError

from app.domain.units.models import UnitAbclSnapshot, UnitEvent
from app.domain.units.secret_models import UnitSecret
from tests.test_mcp import _join_workspace, _mint
from tests.test_unit_secrets import _recipient, armored


def _me(client) -> UUID:
    return UUID(client.get("/api/auth/me").json()["data"]["user"]["id"])


@pytest.fixture
def member_trail(authed_client, db):
    """A non-owner admin who recorded events (session + token), a secret
    and a snapshot in the owner's workspace."""
    joiner = _join_workspace(authed_client, "admin")
    user_id = _me(joiner)
    part = joiner.post("/api/parts", json={"name": "Board", "part_type": "local"})
    unit = joiner.post(
        "/api/units", json={"part_id": part.json()["data"]["id"], "kind": "device"}
    ).json()["data"]
    token = _mint(joiner, scope="full")["token"]
    r = joiner.post(
        f"/api/units/{unit['id']}/state",
        json={"state": "flashed"},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert r.status_code == 200, r.text
    recips = [_recipient(authed_client, "YK-1"), _recipient(authed_client, "YK-2")]
    r = joiner.post(
        f"/api/units/{unit['id']}/secrets",
        json={"kind": "mcu_key", "label": "", "ciphertext": armored(), "recipient_ids": recips},
    )
    assert r.status_code == 201, r.text
    r = joiner.post(f"/api/units/{unit['id']}/abcl/snapshots", json={"reason": "ship"})
    assert r.status_code == 201, r.text
    return user_id, UUID(unit["id"])


def test_deleting_an_actor_user_nulls_the_unit_trail(member_trail, db):
    user_id, unit_id = member_trail
    with db.begin_nested():
        # Signing up gave the joiner a workspace of their own; it goes first.
        db.execute(text("DELETE FROM workspaces WHERE owner_user_id = :id"), {"id": user_id})
        db.execute(text("DELETE FROM users WHERE id = :id"), {"id": user_id})
    db.expire_all()
    events = db.execute(select(UnitEvent).where(UnitEvent.unit_id == unit_id)).scalars().all()
    assert len(events) >= 3
    assert all(e.actor_user_id is None and e.actor_token_id is None for e in events)
    secret = db.execute(select(UnitSecret).where(UnitSecret.unit_id == unit_id)).scalar_one()
    assert secret.created_by is None
    snap = db.execute(
        select(UnitAbclSnapshot).where(UnitAbclSnapshot.unit_id == unit_id)
    ).scalar_one()
    assert snap.created_by is None


@pytest.mark.parametrize(
    "sql",
    [
        "UPDATE unit_events SET actor_user_id = NULL WHERE unit_id = :u",
        "UPDATE unit_events SET actor_token_id = NULL WHERE unit_id = :u",
        "UPDATE unit_secrets SET created_by = NULL WHERE unit_id = :u",
        "UPDATE unit_abcl_snapshots SET created_by = NULL WHERE unit_id = :u",
    ],
)
def test_a_direct_update_of_the_actor_columns_is_still_refused(member_trail, db, sql):
    _user_id, unit_id = member_trail
    with pytest.raises(DBAPIError):
        with db.begin_nested():
            db.execute(text(sql), {"u": unit_id})
