"""`core/csv_safety` — no operator-job report cell starts a formula.

The reports carry user-supplied text (part names, MPNs, category and CAD
entry names) and the runbooks tell a human to open them before
`--apply`. Pure: no DB.
"""
from __future__ import annotations

import csv
import io
import uuid
from pathlib import Path

import pytest

from app.core.csv_safety import FORMULA_LEADERS, neutralise, safe_row
from app.domain.categories import refine
from app.domain.parts.services import part_role_strip

APP = Path(__file__).resolve().parents[1] / "app"

# Reports that predate the shared helper and write provider/spec values a
# rollback reads back; they are not user-named free text. Adding a NEW
# writer here needs the same argument, not just the entry.
_LEGACY_WRITERS = frozenset(
    {
        "domain/categories/seed.py",
        "domain/eda/model_placement_job.py",
        "domain/parts/services/provider_refresh_report.py",
        "domain/parts/services/spec_normalize_report.py",
    }
)


@pytest.mark.parametrize("leader", sorted(FORMULA_LEADERS))
def test_a_cell_that_starts_a_formula_gets_an_apostrophe(leader):
    cell = f"{leader}HYPERLINK(\"http://x\",\"y\")"

    assert neutralise(cell) == f"'{cell}"


@pytest.mark.parametrize("cell", ["", "R 10k 0402", "GRM155R71C104KA88D", "a=b", "0.05"])
def test_ordinary_text_is_left_alone(cell):
    assert neutralise(cell) == cell


@pytest.mark.parametrize("cell", ["-0.05", "+3", "-1e-3", "-.5", "-12"])
def test_a_plain_number_stays_a_number(cell):
    assert neutralise(cell) == cell


@pytest.mark.parametrize("cell", ["-1+cmd|' /C calc'!A0", "-inf", "+nan", "-1_0", "-5V LDO"])
def test_only_a_plain_number_is_exempt(cell):
    assert neutralise(cell) == f"'{cell}"


def test_safe_row_neutralises_text_and_keeps_verbatim_columns_and_non_text():
    row = {"name": "=1+1", "old_name": "=1+1", "count": 3, "missing": None}

    assert safe_row(row, verbatim=frozenset({"old_name"})) == {
        "name": "'=1+1",
        "old_name": "=1+1",
        "count": 3,
        "missing": None,
    }
    assert row["name"] == "=1+1"  # a copy, not a mutation


def test_a_job_report_neutralises_a_hostile_part_name():
    row = refine.RefineRow(
        workspace_id=uuid.uuid4(),
        part_id=uuid.uuid4(),
        part_name='=HYPERLINK("http://x","click")',
        mpn="@SUM(A1)",
        action=refine.STAYED,
        before="Capacitors",
        after="",
        rule="",
        reason="-unmatched",
    )
    stream = io.StringIO()

    refine.write_report([row], stream)

    (written,) = csv.DictReader(io.StringIO(stream.getvalue()))
    assert written["part_name"] == "'=HYPERLINK(\"http://x\",\"click\")"
    assert written["mpn"] == "'@SUM(A1)"
    assert written["reason"] == "'-unmatched"
    assert written["before"] == "Capacitors"


def test_the_role_strip_report_keeps_only_the_recovery_copy_verbatim():
    """`old_name` is what a rollback restores; `detected_role` is just
    what the detector read out of it, so it is neutralised."""
    assert part_role_strip._neutralise("=cmd", "old_name") == "=cmd"
    assert part_role_strip._neutralise("=cmd", "detected_role") == "'=cmd"
    assert part_role_strip._neutralise("=cmd", "new_name") == "'=cmd"


def test_every_csv_writer_under_app_uses_the_shared_guard():
    """A new report that forgets the guard fails here, not in review."""
    unguarded = []
    for path in sorted(APP.rglob("*.py")):
        source = path.read_text(encoding="utf-8")
        if "csv.writer(" not in source and "csv.DictWriter(" not in source:
            continue
        relative = path.relative_to(APP).as_posix()
        if relative in _LEGACY_WRITERS:
            continue
        if "csv_safety" not in source:
            unguarded.append(relative)

    assert unguarded == []
