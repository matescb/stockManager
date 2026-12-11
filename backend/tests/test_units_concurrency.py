"""Units under concurrency (ADR-0038): the stock rule and containment.

Two real sessions, deterministic order: the second writer LOADS the unit
before the first commits (so its in-memory copy is stale), then writes
after. ``record_event`` must lock and re-read the unit, so the second
writer sees the first one's result instead of its stale copy:

* a unit that already left stock does not leave it again (one -1 row);
* two crossing installs cannot both pass the cycle check (A->B->A).
"""

from __future__ import annotations

import threading
import time
from decimal import Decimal
from uuid import UUID

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.domain.stock.models import StockEntry
from app.domain.stock.service import current_quantity
from app.domain.units import service as units_service
from app.domain.units.models import Unit
from app.infra.db import SessionLocal
from app.main import app
from tests._factories import signup_user

pytestmark = pytest.mark.real_db

# Long enough for the second writer to reach its lock wait before the
# first commits; correctness does not depend on it (the stale read is
# taken before the first commit regardless).
_HEAD_START_S = 0.5


@pytest.fixture
def c() -> TestClient:
    client = TestClient(app)
    signup_user(client)
    return client


def _part(c) -> str:
    r = c.post("/api/parts", json={"name": "Board", "part_type": "local"})
    assert r.status_code == 201, r.text
    return r.json()["data"]["id"]


def _unit(c, part, **extra) -> dict:
    r = c.post("/api/units", json={"part_id": part, "kind": "board", **extra})
    assert r.status_code == 201, r.text
    return r.json()["data"]


def _race(first, second) -> list[BaseException]:
    """Run ``first`` (which flushes but does not commit) then ``second`` in
    a thread, commit ``first`` after a head start, join ``second``."""
    errors: list[BaseException] = []

    def run_second():
        try:
            second()
        except BaseException as exc:  # noqa: BLE001 - reported to the test
            errors.append(exc)

    first_session = first()
    t = threading.Thread(target=run_second)
    t.start()
    time.sleep(_HEAD_START_S)
    first_session.commit()
    first_session.close()
    t.join(timeout=15)
    assert not t.is_alive(), "second writer deadlocked"
    return errors


def test_concurrent_leave_stock_writes_one_unit_out(c):
    part = _part(c)
    r = c.post("/api/stock/add", json={"part_id": part, "quantity": 5, "lot": {"name": "L"}})
    assert r.status_code == 200, r.text
    lot = r.json()["data"]["lot_id"]
    u = _unit(c, part, source_lot_id=lot)
    place = c.post("/api/places", json={"name": "ACME", "kind": "customer"})
    place_id = place.json()["data"]["id"]

    s1, s2 = SessionLocal(), SessionLocal()
    ws = s1.get(Unit, UUID(u["id"])).workspace_id
    stale = units_service.get_unit(s2, workspace_id=ws, unit_id=UUID(u["id"]))
    actor = units_service.Actor(user_id=None)

    def first():
        unit = units_service.get_unit(s1, workspace_id=ws, unit_id=UUID(u["id"]))
        units_service.record_event(
            s1, workspace_id=ws, unit=unit, kind="moved",
            payload={"place_id": place_id}, actor=actor,
        )
        return s1

    def second():
        units_service.record_event(
            s2, workspace_id=ws, unit=stale, kind="state_changed",
            payload={"to": "scrapped"}, actor=actor,
        )
        s2.commit()

    errors = _race(first, second)
    s2.close()
    assert errors == []

    with SessionLocal() as s:
        qty = current_quantity(s, workspace_id=ws, part_id=UUID(part), lot_id=UUID(lot))
        outs = s.execute(
            select(func.count()).select_from(StockEntry).where(
                StockEntry.lot_id == UUID(lot), StockEntry.operation_type == "unit_out"
            )
        ).scalar_one()
        unit = s.get(Unit, UUID(u["id"]))
        assert (qty, outs) == (Decimal(4), 1)
        assert unit.state == "scrapped" and unit.place_id == UUID(place_id)
        assert units_service.cache_of(unit) == units_service.replay(
            s, workspace_id=ws, unit_id=unit.id
        )


def test_crossing_installs_cannot_form_a_cycle(c):
    part = _part(c)
    a, b = _unit(c, part)["id"], _unit(c, part)["id"]
    s1, s2 = SessionLocal(), SessionLocal()
    ws = s1.get(Unit, UUID(a)).workspace_id
    actor = units_service.Actor(user_id=None)
    # s2 has both rows in hand, uncontained, before s1 installs A into B.
    b_in_s2 = units_service.get_unit(s2, workspace_id=ws, unit_id=UUID(b))
    units_service.get_unit(s2, workspace_id=ws, unit_id=UUID(a))

    def first():
        unit = units_service.get_unit(s1, workspace_id=ws, unit_id=UUID(a))
        units_service.record_event(
            s1, workspace_id=ws, unit=unit, kind="installed",
            payload={"parent_unit_id": b}, actor=actor,
        )
        return s1

    def second():
        try:
            units_service.record_event(
                s2, workspace_id=ws, unit=b_in_s2, kind="installed",
                payload={"parent_unit_id": a}, actor=actor,
            )
            s2.commit()
        except Exception:
            s2.rollback()
            raise

    errors = _race(first, second)
    s2.close()
    assert len(errors) == 1, errors
    assert isinstance(errors[0], units_service.UnitError)
    assert errors[0].code == "unit.containment_cycle"
    with SessionLocal() as s:
        parents = {
            str(u.id): u.parent_unit_id
            for u in s.execute(select(Unit).where(Unit.id.in_([UUID(a), UUID(b)]))).scalars()
        }
        assert parents == {a: UUID(b), b: None}
