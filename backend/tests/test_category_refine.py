"""The `category-refine` job — parametric CAD plan, phase 2 item 6.

Parts filed directly under a seed root move into the seed leaf their
stored description and specs name. Pinned here: what moves, what stays
(ambiguous, unmatched, filed below the root, leaf missing), the dry run
writes nothing, one audit row per moved part, workspace isolation, the
gap list, and the `run_job` wiring (`--apply` needs `--report`).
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
from app.domain.categories.models import PartCategory
from app.domain.categories.refine import (
    AUDIT_ACTION,
    CSV_COLUMNS,
    GAP,
    MOVED,
    STAYED,
    WOULD_MOVE,
    run_category_refine,
)
from app.domain.categories.seed import seed_all_workspaces
from app.domain.custom_fields.models import CustomField
from app.domain.parts.models import Part
from app.domain.workspaces.models import Workspace
from app.main import app
from tests._factories import create_part, signup_user


class Tenant:
    def __init__(self, db) -> None:
        self.db = db
        self.client = TestClient(app)
        signed = signup_user(self.client, email=f"r-{uuid.uuid4().hex[:8]}@example.com")
        self.ws = db.get(Workspace, uuid.UUID(signed.json()["data"]["workspace_id"]))
        seed_all_workspaces(db, apply=True, workspace_id=self.ws.id)
        db.commit()

    def category(self, path: str) -> PartCategory:
        parent = None
        for name in path.split(" / "):
            parent = self.db.execute(
                select(PartCategory)
                .where(PartCategory.workspace_id == self.ws.id)
                .where(PartCategory.name == name)
                .where(PartCategory.parent_id == (parent.id if parent else None))
                if parent
                else select(PartCategory)
                .where(PartCategory.workspace_id == self.ws.id)
                .where(PartCategory.name == name)
            ).scalar_one()
        return parent

    def part(self, path: str, description: str | None, **specs: str) -> uuid.UUID:
        part_id = uuid.UUID(
            create_part(
                self.client,
                name=f"P-{uuid.uuid4().hex[:6]}",
                description=description,
                category_id=str(self.category(path).id),
            )
        )
        for key, value in specs.items():
            self.db.add(
                CustomField(
                    workspace_id=self.ws.id,
                    object_type="part",
                    object_id=part_id,
                    key=key,
                    value=value,
                    source="provider",
                )
            )
        self.db.commit()
        return part_id

    def path_of(self, part_id: uuid.UUID) -> str:
        part = self.db.get(Part, part_id)
        self.db.refresh(part)
        category = self.db.get(PartCategory, part.category_id)
        parent = self.db.get(PartCategory, category.parent_id) if category.parent_id else None
        return f"{parent.name} / {category.name}" if parent else category.name


def _run(db, ws, *, apply: bool) -> tuple[int, list[dict]]:
    stream = io.StringIO()
    count = run_category_refine(db, apply=apply, workspace_id=ws.id, stream=stream)
    return count, list(csv.DictReader(io.StringIO(stream.getvalue())))


@pytest.fixture
def tenant(db) -> Tenant:
    return Tenant(db)


def test_root_parts_move_to_the_leaf_their_evidence_names(db, tenant):
    ceramic = tenant.part("Capacitors", "CAP CER 0.1UF 50V X7R 0402", package="0402")
    elyt = tenant.part("Capacitors", "CAP ALUM 100UF 20% 25V SMD")
    zener = tenant.part("Diodes", None, vz="5.1 V", package="SOD-123")
    bead = tenant.part("Inductors", "FERRITE BEAD 600 OHM 0603 1LN", package="0603")

    count, rows = _run(db, tenant.ws, apply=True)
    db.commit()

    assert count == 4
    assert [tenant.path_of(p) for p in (ceramic, elyt, zener, bead)] == [
        "Capacitors / Ceramic",
        "Capacitors / Electrolytic",
        "Diodes / Zener",
        "Inductors / Ferrite bead",
    ]
    moved = {row["part_id"]: row for row in rows if row["action"] == MOVED}
    assert moved[str(ceramic)]["before"] == "Capacitors"
    assert moved[str(ceramic)]["after"] == "Capacitors / Ceramic"
    assert moved[str(ceramic)]["rule"] == "description:cer"
    assert moved[str(zener)]["rule"] == "spec vz"
    audits = db.execute(
        select(AuditLog).where(AuditLog.workspace_id == tenant.ws.id).where(
            AuditLog.action == AUDIT_ACTION
        )
    ).scalars().all()
    assert sorted(str(a.target_ids[0]) for a in audits) == sorted(moved)
    assert all(len(a.target_ids) == 1 for a in audits)


def test_dry_run_reports_and_writes_nothing(db, tenant):
    part = tenant.part("Capacitors", "CAP TANT 10UF 16V 10% 1206")
    count, rows = _run(db, tenant.ws, apply=False)
    db.rollback()
    assert count == 1
    assert [row["action"] for row in rows if row["part_id"] == str(part)][0] == WOULD_MOVE
    assert tenant.path_of(part) == "Capacitors"
    assert not db.execute(
        select(AuditLog).where(AuditLog.action == AUDIT_ACTION)
    ).scalars().all()


def test_ambiguous_and_unmatched_parts_stay_and_are_listed(db, tenant):
    ambiguous = tenant.part("Capacitors", "CAP FILM 1UF 63V", dielectric="X7R")
    unknown = tenant.part("Capacitors", "CAP 100UF 25V")
    _, rows = _run(db, tenant.ws, apply=True)
    db.commit()
    by_id = {row["part_id"]: row for row in rows if row["action"] == STAYED}
    assert by_id[str(ambiguous)]["reason"].startswith("ambiguous")
    assert "no rule matched" in by_id[str(unknown)]["reason"]
    assert tenant.path_of(ambiguous) == tenant.path_of(unknown) == "Capacitors"


def test_a_part_a_human_filed_below_the_root_is_never_touched(db, tenant):
    """Filed under Film by hand, described as ceramic: not a candidate."""
    part = tenant.part("Capacitors / Film", "CAP CER 0.1UF 50V X7R 0402")
    _, rows = _run(db, tenant.ws, apply=True)
    db.commit()
    assert tenant.path_of(part) == "Capacitors / Film"
    assert str(part) not in {row["part_id"] for row in rows if row["action"] != GAP}


def test_a_missing_leaf_is_reported_not_created(db, tenant):
    leaf = tenant.category("Capacitors / Tantalum")
    leaf.archived_at = leaf.created_at
    db.commit()
    part = tenant.part("Capacitors", "CAP TANT 10UF 16V")
    _, rows = _run(db, tenant.ws, apply=True)
    db.commit()
    row = next(r for r in rows if r["part_id"] == str(part))
    assert row["action"] == STAYED and "run category-seed" in row["reason"]
    assert tenant.path_of(part) == "Capacitors"


def test_gap_list_names_parametric_parts_without_a_package(db, tenant):
    no_pkg = tenant.part("Capacitors", "CAP CER 1UF 25V X5R")
    ok = tenant.part("Resistors", "RES 10K 0402", package="0402 (1005 Metric)")
    ic = tenant.part("ICs", "MCU 32BIT")
    _, rows = _run(db, tenant.ws, apply=False)
    gaps = {row["part_id"]: row for row in rows if row["action"] == GAP}
    assert gaps[str(no_pkg)]["before"] == "Capacitors / Ceramic"  # after the move
    assert gaps[str(no_pkg)]["reason"] == "no package spec"
    assert str(ok) not in gaps
    assert str(ic) not in gaps
    assert list(rows[0]) == list(CSV_COLUMNS)


def test_other_workspaces_are_neither_read_nor_moved(db, tenant):
    other = Tenant(db)
    theirs = other.part("Capacitors", "CAP CER 0.1UF 50V X7R 0402")
    _, rows = _run(db, tenant.ws, apply=True)
    db.commit()
    assert {row["workspace_id"] for row in rows} <= {str(tenant.ws.id)}
    assert other.path_of(theirs) == "Capacitors"


def test_run_job_requires_report_with_apply(tmp_path, tenant):
    assert run_job_main(["category-refine", "--apply"]) == 2
    report = tmp_path / "refine.csv"
    code = run_job_main(
        ["category-refine", "--workspace", str(tenant.ws.id), "--report", str(report)]
    )
    assert code == 0
    assert report.read_text().startswith(",".join(CSV_COLUMNS))


def test_run_job_refuses_a_flag_it_does_not_read():
    assert run_job_main(["category-refine", "--adopt-name-held"]) == 2
