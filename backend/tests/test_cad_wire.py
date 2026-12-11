"""The `cad-wire` job and the canonical library data it reads.

Pinned: the committed TOML loads (one symbol per class, each class its
own footprints — a C_ footprint never serves resistors); a wired
category gets its class's hosted canonical symbol and package rows; a
canonical NAME held by a non-canonical entry is reported, not wired,
unless `--adopt-name-held`; a value a user set is kept; dry run writes
nothing; isolation; and the `run_job` flag plumbing.
"""
from __future__ import annotations

import csv
import io
import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.cli.run_job import main as run_job_main
from app.domain.audit.models import AuditLog
from app.domain.categories.cad_canonical import load_library
from app.domain.categories.cad_wire import (
    AUDIT_ACTION,
    KEPT,
    MISSING,
    NAME_HELD,
    SET,
    UNCHANGED,
    WOULD_SET,
    run_cad_wire,
)
from app.domain.categories.models import CategoryPackageFootprint, PartCategory
from app.domain.categories.seed import seed_all_workspaces
from app.domain.eda.models import EdaFootprint, EdaSymbol
from app.domain.workspaces.models import Workspace
from app.main import app
from tests._factories import signup_user


def test_the_committed_library_keeps_classes_apart():
    library = load_library()
    assert library.symbols["resistor"] == "R"
    assert library.symbols["capacitor"] == "C"
    resistor = dict(library.footprints["resistor"])
    capacitor = dict(library.footprints["capacitor"])
    assert resistor["0402"] == "R_0402_1005Metric"
    assert capacitor["0402"] == "C_0402_1005Metric"
    assert not set(resistor.values()) & set(capacitor.values())
    prefixes = {"resistor": "R_", "capacitor": "C_", "led": "LED_", "fuse": "Fuse_"}
    for cls, prefix in prefixes.items():
        assert all(name.startswith(prefix) for _, name in library.footprints[cls]), cls
    assert ("Capacitors / Ceramic", "capacitor") in library.wiring
    assert all(path != "Capacitors" for path, _ in library.wiring)


def test_the_script_and_the_server_read_the_same_list():
    """`scripts/cad_canonical_seed.py` keeps working off the moved file."""
    import importlib.util
    from pathlib import Path

    script = Path(__file__).resolve().parents[2] / "scripts" / "cad_canonical_seed.py"
    spec = importlib.util.spec_from_file_location("cad_seed_for_wire_test", script)
    seed = importlib.util.module_from_spec(spec)
    import sys

    sys.modules[spec.name] = seed
    spec.loader.exec_module(seed)
    entries = seed.load_entries(seed.DEFAULT_ENTRIES)
    wiring = seed.load_wiring(seed.DEFAULT_WIRING, entries)
    library = load_library()
    for cls, name in library.symbols.items():
        assert entries.symbol_for(cls).name == name
    assert dict(library.wiring) == wiring


class Tenant:
    def __init__(self, db) -> None:
        self.db = db
        self.client = TestClient(app)
        signed = signup_user(self.client, email=f"w-{uuid.uuid4().hex[:8]}@example.com")
        self.ws = db.get(Workspace, uuid.UUID(signed.json()["data"]["workspace_id"]))
        seed_all_workspaces(db, apply=True, workspace_id=self.ws.id)
        db.commit()

    def hosted(self, model, name: str, source: str = "canonical"):
        row = model(
            workspace_id=self.ws.id,
            name=name,
            sha256=uuid.uuid4().hex * 2,
            size_bytes=1,
            source=source,
        )
        self.db.add(row)
        self.db.commit()
        return row

    def category(self, path: str) -> PartCategory:
        parent_id = None
        row = None
        for name in path.split(" / "):
            row = self.db.execute(
                select(PartCategory)
                .where(PartCategory.workspace_id == self.ws.id)
                .where(PartCategory.name == name)
                .where(
                    PartCategory.parent_id == parent_id
                    if parent_id
                    else PartCategory.parent_id.is_(None)
                )
            ).scalar_one()
            parent_id = row.id
        self.db.refresh(row)
        return row

    def own_map(self, path: str) -> dict[str, uuid.UUID]:
        category = self.category(path)
        return {
            row.package: row.footprint_id
            for row in self.db.execute(
                select(CategoryPackageFootprint).where(
                    CategoryPackageFootprint.category_id == category.id
                )
            ).scalars()
        }


def _run(db, ws, *, apply: bool, adopt: bool = False) -> tuple[int, list[dict]]:
    stream = io.StringIO()
    count = run_cad_wire(
        db, apply=apply, workspace_id=ws.id, adopt_name_held=adopt, stream=stream
    )
    return count, list(csv.DictReader(io.StringIO(stream.getvalue())))


def _row(rows, category, kind, package=""):
    return next(
        r
        for r in rows
        if r["category"] == category and r["kind"] == kind and r["package"] == package
    )


@pytest.fixture
def tenant(db) -> Tenant:
    return Tenant(db)


def test_wires_symbol_and_package_map_per_class(db, tenant):
    r_symbol = tenant.hosted(EdaSymbol, "R")
    c_symbol = tenant.hosted(EdaSymbol, "C")
    r0402 = tenant.hosted(EdaFootprint, "R_0402_1005Metric")
    c0402 = tenant.hosted(EdaFootprint, "C_0402_1005Metric")

    count, rows = _run(db, tenant.ws, apply=True)
    db.commit()

    # Symbols: R on Resistors, C on Ceramic and on Film. Packages: 0402 on
    # the same three categories, each its OWN class's footprint.
    assert count == 6
    assert tenant.category("Resistors").default_symbol_id == r_symbol.id
    assert tenant.category("Capacitors / Ceramic").default_symbol_id == c_symbol.id
    assert tenant.category("Capacitors").default_symbol_id is None
    assert tenant.own_map("Resistors") == {"0402": r0402.id}
    assert tenant.own_map("Capacitors / Ceramic") == {"0402": c0402.id}
    assert _row(rows, "Resistors", "footprint", "0603")["action"] == MISSING
    assert _row(rows, "Resistors", "symbol")["action"] == SET
    audits = db.execute(
        select(AuditLog)
        .where(AuditLog.workspace_id == tenant.ws.id)
        .where(AuditLog.action == AUDIT_ACTION)
    ).scalars().all()
    assert {a.target_ids[0] for a in audits} == {
        tenant.category(p).id
        for p in ("Resistors", "Capacitors / Ceramic", "Capacitors / Film")
    }

    second, rows = _run(db, tenant.ws, apply=True)
    assert second == 0
    assert _row(rows, "Resistors", "symbol")["action"] == UNCHANGED


def test_only_classes_whose_entry_is_hosted_are_planned(db, tenant):
    tenant.hosted(EdaSymbol, "R")
    _, rows = _run(db, tenant.ws, apply=False)
    assert sum(1 for r in rows if r["action"] == WOULD_SET) == 1


def test_a_name_held_by_a_non_canonical_entry_is_reported_not_wired(db, tenant):
    vendor = tenant.hosted(EdaSymbol, "R", source="snapeda")
    held_fp = tenant.hosted(EdaFootprint, "D_SOD-323", source="manual")

    _, rows = _run(db, tenant.ws, apply=True)
    db.commit()
    assert _row(rows, "Resistors", "symbol")["action"] == NAME_HELD
    assert "source=snapeda" in _row(rows, "Resistors", "symbol")["reason"]
    assert _row(rows, "Diodes / Schottky", "footprint", "SOD-323")["action"] == NAME_HELD
    assert tenant.category("Resistors").default_symbol_id is None

    _, rows = _run(db, tenant.ws, apply=True, adopt=True)
    db.commit()
    assert _row(rows, "Resistors", "symbol")["action"] == SET
    assert "adopting" in _row(rows, "Resistors", "symbol")["reason"]
    assert tenant.category("Resistors").default_symbol_id == vendor.id
    assert tenant.own_map("Diodes / Schottky")["SOD-323"] == held_fp.id


def test_a_value_somebody_set_is_kept(db, tenant):
    tenant.hosted(EdaSymbol, "R")
    mine = tenant.hosted(EdaSymbol, "MyResistor", source="manual")
    category = tenant.category("Resistors")
    category.default_symbol_id = mine.id
    db.commit()
    _, rows = _run(db, tenant.ws, apply=True)
    db.commit()
    assert _row(rows, "Resistors", "symbol")["action"] == KEPT
    assert tenant.category("Resistors").default_symbol_id == mine.id


def test_dry_run_writes_nothing(db, tenant):
    tenant.hosted(EdaSymbol, "R")
    tenant.hosted(EdaFootprint, "R_0402_1005Metric")
    count, _ = _run(db, tenant.ws, apply=False)
    db.rollback()
    assert count == 2
    assert tenant.category("Resistors").default_symbol_id is None
    assert tenant.own_map("Resistors") == {}


def test_another_workspaces_entries_are_never_wired(db, tenant):
    other = Tenant(db)
    other.hosted(EdaSymbol, "R")
    _, rows = _run(db, tenant.ws, apply=True)
    db.commit()
    assert _row(rows, "Resistors", "symbol")["action"] == MISSING
    assert {r["workspace_id"] for r in rows} == {str(tenant.ws.id)}


def test_run_job_accepts_adopt_only_for_cad_wire(tenant):
    assert run_job_main(["cad-wire", "--workspace", str(tenant.ws.id), "--adopt-name-held"]) == 0
    assert run_job_main(["symbol-collapse", "--adopt-name-held"]) == 2
