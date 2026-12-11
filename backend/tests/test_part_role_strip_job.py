"""`part-rename --strip-role` — project roles out of part names, in bulk.

The rules pinned here:

* a dry run writes nothing — no name, no alias, no note, no audit row —
  and its CSV lists `rename` and `review` rows (old, new, role, rule);
* `--apply` renames a `role` to the rendered template name or the MPN
  (+ the generic function the name had), parks the old name in the
  `alias` custom field and appends `named by role: …` to the notes once;
* a `review` is never renamed; a part whose `alias` slot is taken, or
  with no MPN and no rendered name, is skipped with a reason;
* a second run renames nothing;
* the flag only reaches `part-rename`, and not together with
  `--include-free`.
"""
from __future__ import annotations

import csv
import uuid
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import select

from app.cli.run_job import JOBS, _options_for, _parse_args, main
from app.cli.run_job_operator import run_part_rename_job
from app.cli.run_job_options import JobConfigError, JobOptions
from app.domain.audit.models import AuditLog
from app.domain.custom_fields.models import CustomField
from app.domain.parts.models import Part
from app.domain.parts.naming import ALIAS_CUSTOM_FIELD_KEY
from app.domain.parts.services.part_role_strip import (
    STRIP_REPORT_COLUMNS,
    StripCounts,
    strip_roles,
)
from tests._factories import signup_user


def _workspace(client) -> uuid.UUID:
    return uuid.UUID(signup_user(client).json()["data"]["workspace_id"])


def _part(db: Any, workspace_id: uuid.UUID, name: str, **columns: Any) -> Part:
    part = Part(workspace_id=workspace_id, part_type="local", name=name, **columns)
    db.add(part)
    db.flush()
    return part


def _spec(db: Any, part: Part, key: str, value: str) -> None:
    db.add(
        CustomField(
            workspace_id=part.workspace_id,
            object_type="part",
            object_id=part.id,
            key=key,
            value=value,
            source="provider",
        )
    )
    db.flush()


def _alias(db: Any, part: Part) -> str | None:
    row = db.execute(
        select(CustomField)
        .where(CustomField.workspace_id == part.workspace_id)
        .where(CustomField.object_id == part.id)
        .where(CustomField.key == ALIAS_CUSTOM_FIELD_KEY)
    ).scalars().first()
    return row.value if row is not None else None


def _run(db: Any, path: Path, **kwargs: Any) -> StripCounts:
    with path.open("w", encoding="utf-8", newline="") as handle:
        return strip_roles(db, stream=handle, **kwargs)


def _rows(path: Path) -> list[dict[str, str]]:
    with path.open(encoding="utf-8", newline="") as handle:
        return list(csv.DictReader(handle))


@pytest.fixture
def report_path(tmp_path: Path) -> Path:
    return tmp_path / "strip-role.csv"


def test_a_dry_run_reports_and_writes_nothing(authed_client, db, report_path):
    ws = _workspace(authed_client)
    role = _part(db, ws, "1M 1% - Return-node bias and servo sense",
                 mpn="CRCW04021M00FKED")
    unsure = _part(db, ws, "Header - main board")
    _part(db, ws, "TPS61022RWUR boost converter", mpn="TPS61022RWUR")

    counts = _run(db, report_path)

    assert (counts.renamed, counts.review, counts.skipped) == (1, 1, 0)
    assert role.name == "1M 1% - Return-node bias and servo sense"
    assert _alias(db, role) is None and role.notes_markdown is None
    assert db.execute(select(AuditLog).where(AuditLog.action == "part.bulk_renamed")
                      ).first() is None
    rows = _rows(report_path)
    assert list(rows[0]) == list(STRIP_REPORT_COLUMNS)
    by_part = {row["part_id"]: row for row in rows}
    assert by_part[str(role.id)]["new_name"] == "CRCW04021M00FKED"
    assert by_part[str(role.id)]["detected_role"] == "Return-node bias and servo sense"
    assert by_part[str(role.id)]["rule"] == "separator"
    assert by_part[str(role.id)]["action"] == "rename"
    assert by_part[str(unsure.id)]["action"] == "review"
    assert by_part[str(unsure.id)]["new_name"] == ""


def test_apply_renames_keeps_alias_and_notes_once(authed_client, db, report_path):
    ws = _workspace(authed_client)
    part = _part(db, ws, "AMS1117-3.3 LDO for servo board", mpn="AMS1117-3.3",
                 notes_markdown="Bought at TME.")

    counts = _run(db, report_path, apply=True)
    db.flush()

    assert counts.renamed == 1
    assert part.name == "AMS1117-3.3 LDO"
    assert _alias(db, part) == "AMS1117-3.3 LDO for servo board"
    assert part.notes_markdown == "Bought at TME.\n\nnamed by role: for servo board"
    audit = db.execute(
        select(AuditLog).where(AuditLog.action == "part.bulk_renamed")
    ).scalars().all()
    assert len(audit) == 1
    assert "mode=strip_role" in audit[0].comment
    assert "servo" not in audit[0].comment

    again = _run(db, report_path, apply=True)
    assert again.renamed == 0
    assert part.notes_markdown.count("named by role") == 1


def test_a_renderable_template_wins_over_the_mpn(authed_client, db, report_path):
    ws = _workspace(authed_client)
    r = authed_client.post(
        "/api/categories",
        json={"name": "Resistors", "value_template": "{resistance} {tolerance} {package}",
              "refdes_prefix": "R"},
    )
    category_id = uuid.UUID(r.json()["data"]["id"])
    part = _part(db, ws, "1k 1% 0402 - TL431 ref low-Z filter R",
                 mpn="RC0402FR-071KL", category_id=category_id)
    for key, value in (("resistance", "1 kΩ"), ("tolerance", "1%"), ("package", "0402")):
        _spec(db, part, key, value)

    _run(db, report_path, apply=True)

    assert part.name == "R 1 kΩ 1% 0402"


def test_alias_taken_or_no_target_is_skipped(authed_client, db, report_path):
    ws = _workspace(authed_client)
    taken = _part(db, ws, "BAT54 - D3 reverse protection", mpn="BAT54")
    db.add(CustomField(workspace_id=ws, object_type="part", object_id=taken.id,
                       key=ALIAS_CUSTOM_FIELD_KEY, value="older", source="manual"))
    orphan = _part(db, ws, "100 nF 50V X7R - decoupling")
    db.flush()

    counts = _run(db, report_path, apply=True)

    assert (counts.renamed, counts.skipped) == (0, 2)
    assert taken.name == "BAT54 - D3 reverse protection"
    assert orphan.name == "100 nF 50V X7R - decoupling"
    reasons = {row["part_id"]: row["reason"] for row in _rows(report_path)}
    assert reasons == {str(taken.id): "alias_exists", str(orphan.id): "no_target"}


def test_workspace_scope(authed_client, db, report_path):
    ws = _workspace(authed_client)
    other = _workspace(authed_client)
    mine = _part(db, ws, "STM32F103C8T6 - Servo integrator", mpn="STM32F103C8T6")
    theirs = _part(db, other, "STM32G071 - Servo integrator", mpn="STM32G071")

    _run(db, report_path, apply=True, workspace_id=ws)

    assert mine.name == "STM32F103C8T6"
    assert theirs.name == "STM32G071 - Servo integrator"


def test_strip_role_reaches_part_rename_only(capsys) -> None:
    options = _options_for(
        "part-rename", _parse_args(["part-rename", "--strip-role"]), JOBS
    )
    assert options is not None and options.strip_role is True

    exit_code = main(["spec-normalize", "--strip-role"], jobs=JOBS,
                     session_factory=_no_session)
    assert exit_code == 2
    assert "takes no --strip-role" in capsys.readouterr().err


def test_strip_role_and_include_free_are_separate_sweeps(db) -> None:
    with pytest.raises(JobConfigError):
        run_part_rename_job(db, JobOptions(strip_role=True, include_free=True))


def _no_session():
    raise AssertionError("the flag check must run before any session is opened")


async def test_search_finds_a_renamed_part_by_its_old_name(authed_client, db, report_path):
    from tests.test_mcp import _mint, call, mcp_session

    me = authed_client.get("/api/auth/me").json()["data"]
    ws = uuid.UUID(me["workspaces"][0]["id"])
    part = _part(db, ws, "STM32F103C8T6 - Servo integrator", mpn="STM32F103C8T6")
    _run(db, report_path, apply=True)
    db.commit()
    assert part.name == "STM32F103C8T6"

    listed = authed_client.get("/api/parts", params={"q": "servo integ"}).json()["data"]
    assert [p["id"] for p in listed] == [str(part.id)]
    found = authed_client.get("/api/search", params={"q": "Servo integrator"}).json()
    assert [p["id"] for p in found["data"]["parts"]] == [str(part.id)]
    token = _mint(authed_client, read_only=True)["token"]
    async with mcp_session(token) as s:
        out = await call(s, "search_parts", query="servo integrator")
    assert [p["id"] for p in out["parts"]] == [str(part.id)]
