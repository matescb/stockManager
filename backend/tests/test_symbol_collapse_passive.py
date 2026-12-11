"""`symbol-collapse`, plan Phase 3 item 8: plain passive symbols and orphans.

Phase 1 gave a category a HOSTED default symbol (`default_symbol_id`,
alembic 0092), whose pins this job can read. In a category that resolves
to one, a part's own manual or vendor symbol is cleared when it is a plain
passive symbol the default can stand in for:

* `plain_passive` — two pins, a name matching `^(C|R|L|D|LED|FB)_`, and
  the same pin numbers and pin names as the default (types ignored);
* `identical_pins` — numbers, names and electrical types all equal.

Polarised and non-polarised are never mixed: a `+`/`-` or `A`/`K` pin, or
a polarised name, has to agree with the default. `--archive-orphans`
archives hosted symbols nothing references any more.
"""
from __future__ import annotations

import hashlib
import io
import uuid

import pytest
from sqlalchemy import select

from app.domain.audit.models import AuditLog
from app.domain.eda.models import EdaSymbol
from app.domain.eda.symbol_collapse import (
    ARCHIVE_AUDIT_ACTION,
    AUDIT_ACTION,
    KEPT,
    RULE_IDENTICAL_PINS,
    RULE_PLAIN_PASSIVE,
    RULE_VENDOR_SYMBOL,
    WOULD_ARCHIVE,
    collapse_candidates,
    run_symbol_collapse,
)
from tests._factories import create_part
from tests.test_symbol_collapse import Tenant

_NOT_POLAR = (("1", "~", "passive"), ("2", "~", "passive"))
# Same numbers and names as `_NOT_POLAR`, different electrical type: only
# the name rule can match it.
_LOOSE = (("1", "~", "unspecified"), ("2", "", "unspecified"))
_DIODE = (("1", "K", "passive"), ("2", "A", "passive"))


def _reference_for(name: str) -> str:
    """A Reference prefix unique to the entry name. Every fixture symbol
    shares its pins with some other one on purpose, and the upload's
    geometry-twin check (pins + Reference prefix) would otherwise answer
    the second upload with the first row instead of creating it."""
    digest = hashlib.sha1(name.encode()).hexdigest()[:8]
    return "X" + "".join(chr(ord("a") + int(c, 16)) for c in digest)


def _pinned_symbol(name: str, pins) -> str:
    body = "\n".join(
        f'    (pin {kind} line (at 0 {i * 2.54} 270) (length 2.54)'
        f' (name "{pin_name}" (effects (font (size 1.27 1.27))))'
        f' (number "{number}" (effects (font (size 1.27 1.27)))))'
        for i, (number, pin_name, kind) in enumerate(pins)
    )
    return (
        f'(symbol "{name}" (in_bom yes) (on_board yes)\n'
        f'  (property "Reference" "{_reference_for(name)}" (at 0 0 0))\n'
        f'  (property "Value" "{name}" (at 0 0 0))\n'
        f'  (symbol "{name}_1_1"\n{body}\n  )\n'
        f")\n"
    )


class Lib(Tenant):
    def pinned(self, entry: str, pins, *, source: str = "manual", category_id=None) -> dict:
        upload_source = "canonical" if source == "canonical" else "manual"
        data = {"source": upload_source}
        if category_id:
            data["category_id"] = category_id
        r = self.session.post(
            "/api/eda/symbols",
            files={
                "file": (
                    f"{entry}.kicad_sym",
                    _pinned_symbol(entry, pins).encode(),
                    "application/octet-stream",
                )
            },
            data=data,
        )
        assert r.status_code in (200, 201), r.text
        row = r.json()["data"]
        if source not in ("manual", "canonical"):
            symbol = self.db.get(EdaSymbol, uuid.UUID(row["id"]))
            symbol.source = source
            self.db.flush()
        return row

    def hosted_category(self, name: str, default: dict, **extra) -> dict:
        category = self.category(name, **extra)
        r = self.session.patch(
            f"/api/categories/{category['id']}", json={"default_symbol_id": default["id"]}
        )
        assert r.status_code == 200, r.text
        return r.json()["data"]

    def part_with(self, category: dict, symbol: dict, name: str = "P") -> str:
        part_id = create_part(self.session, name=name, category_id=category["id"])
        # A legacy per-part symbol is what the job collapses; plant it past
        # the parametric-category enforcement (plan item 11) the way an
        # operator would have to.
        self.configure(
            part_id, symbol_id=symbol["id"], override_reason="fixture: legacy per-part symbol"
        )
        return part_id

    def symbol_row(self, symbol: dict) -> EdaSymbol:
        row = self.db.get(EdaSymbol, uuid.UUID(symbol["id"]))
        self.db.refresh(row)
        return row


@pytest.fixture
def ws(db) -> Lib:
    return Lib(db)


@pytest.fixture
def other(db) -> Lib:
    return Lib(db)


def _caps(ws: Lib) -> tuple[dict, dict]:
    canonical = ws.pinned("C", _NOT_POLAR, source="canonical")
    return ws.hosted_category("Ceramic", canonical), canonical


def _rows(stream: io.StringIO) -> list[dict[str, str]]:
    import csv

    return list(csv.DictReader(io.StringIO(stream.getvalue())))


def _audit(db, action: str) -> list[AuditLog]:
    return list(db.execute(select(AuditLog).where(AuditLog.action == action)).scalars())


# ---------------------------------------------------------------------
# The two new rules
# ---------------------------------------------------------------------


def test_a_manual_plain_passive_symbol_collapses_onto_the_hosted_default(ws: Lib, db):
    category, canonical = _caps(ws)
    mine = ws.pinned("C_100n_0402", _LOOSE)
    part_id = ws.part_with(category, mine)
    before = ws.symbol_id_str(part_id)
    assert before.endswith(":C_100n_0402")

    stream = io.StringIO()
    assert run_symbol_collapse(db, apply=True, stream=stream) == 1

    assert ws.config(part_id).symbol_id is None
    after = ws.symbol_id_str(part_id)
    assert after.endswith(":C")
    [row] = _rows(stream)
    assert row["rule"] == RULE_PLAIN_PASSIVE
    assert row["before"] == before
    assert row["after"] == after
    assert row["symbol_id"] == mine["id"]
    # Not archived without --archive-orphans.
    assert ws.symbol_row(mine).archived_at is None


def test_a_vendor_symbol_with_identical_pins_collapses_whatever_its_name(ws: Lib, db):
    category, _ = _caps(ws)
    vendor = ws.pinned("GRM155R71C104KA88D", _NOT_POLAR, source="snapeda")
    part_id = ws.part_with(category, vendor)

    stream = io.StringIO()
    assert run_symbol_collapse(db, apply=True, stream=stream) == 1

    assert ws.config(part_id).symbol_id is None
    assert _rows(stream)[0]["rule"] == RULE_IDENTICAL_PINS


def test_the_default_is_inherited_from_an_ancestor(ws: Lib, db):
    canonical = ws.pinned("C", _NOT_POLAR, source="canonical")
    root = ws.hosted_category("Capacitors", canonical)
    leaf = ws.category("Ceramic", parent_id=root["id"])
    part_id = ws.part_with(leaf, ws.pinned("C_1u_0603", _NOT_POLAR))

    assert run_symbol_collapse(db, apply=True, stream=io.StringIO()) == 1
    assert ws.symbol_id_str(part_id).endswith(":C")


def test_the_diode_rule_matches_pin_names_not_just_numbers(ws: Lib, db):
    canonical = ws.pinned("D", _DIODE, source="canonical")
    category = ws.hosted_category("Diodes", canonical)
    same = ws.part_with(category, ws.pinned("D_1N4148", _DIODE), name="a")
    swapped = ws.part_with(
        category,
        ws.pinned("D_BAT54", (("1", "A", "passive"), ("2", "K", "passive"))),
        name="b",
    )

    stream = io.StringIO()
    assert run_symbol_collapse(db, apply=True, stream=stream) == 1

    assert ws.config(same).symbol_id is None
    assert ws.config(swapped).symbol_id is not None
    kept = [r for r in _rows(stream) if r["action"] == KEPT]
    assert [r["part_id"] for r in kept] == [swapped]
    assert "pin" in kept[0]["detail"]


# ---------------------------------------------------------------------
# Polarity
# ---------------------------------------------------------------------


@pytest.mark.parametrize(
    ("entry", "pins"),
    [
        ("C_100u_Pol", (("1", "+", "passive"), ("2", "-", "passive"))),
        ("C_Polarized_100u", _NOT_POLAR),
        ("C_Tant_10u", _NOT_POLAR),
    ],
)
def test_a_polarised_symbol_never_collapses_onto_a_non_polarised_default(
    ws: Lib, db, entry, pins
):
    category, _ = _caps(ws)
    mine = ws.pinned(entry, pins)
    part_id = ws.part_with(category, mine)

    stream = io.StringIO()
    assert run_symbol_collapse(db, apply=True, stream=stream) == 0

    assert ws.config(part_id).symbol_id == uuid.UUID(mine["id"])
    [row] = _rows(stream)
    assert row["action"] == KEPT
    assert "polar" in row["detail"]


def test_a_non_polarised_symbol_never_collapses_onto_a_polarised_default(ws: Lib, db):
    canonical = ws.pinned("C_Polarized", _NOT_POLAR, source="canonical")
    category = ws.hosted_category("Electrolytic", canonical)
    plain = ws.part_with(category, ws.pinned("C_100n", _NOT_POLAR), name="a")
    polar = ws.part_with(category, ws.pinned("C_Elec_100u", _NOT_POLAR), name="b")

    assert run_symbol_collapse(db, apply=True, stream=io.StringIO()) == 1

    assert ws.config(plain).symbol_id is not None
    assert ws.config(polar).symbol_id is None


# ---------------------------------------------------------------------
# What the new rules leave alone
# ---------------------------------------------------------------------


def test_a_symbol_that_is_not_a_plain_passive_is_kept_and_listed(ws: Lib, db):
    category, _ = _caps(ws)
    three = (("1", "~", "passive"), ("2", "~", "passive"), ("3", "GND", "passive"))
    mine = ws.pinned("C_Feedthrough", three)
    part_id = ws.part_with(category, mine)
    renamed = ws.pinned("CAP_0402", (("1", "~", "unspecified"), ("2", "~", "passive")))
    other_part = ws.part_with(category, renamed, name="Q")

    stream = io.StringIO()
    assert run_symbol_collapse(db, apply=True, stream=stream) == 0

    assert ws.config(part_id).symbol_id is not None
    assert ws.config(other_part).symbol_id is not None
    assert {r["action"] for r in _rows(stream)} == {KEPT}


def test_a_canonical_symbol_on_a_part_is_left_alone(ws: Lib, db):
    category, _ = _caps(ws)
    crystal_like = ws.pinned("C_Feed", _NOT_POLAR, source="canonical")
    part_id = ws.part_with(category, crystal_like)

    assert run_symbol_collapse(db, apply=True, stream=io.StringIO()) == 0
    assert ws.config(part_id).symbol_id == uuid.UUID(crystal_like["id"])


def test_a_text_only_default_keeps_the_old_vendor_rule(ws: Lib, db):
    """No hosted default: the pins cannot be compared, so the manual
    symbol stays and only the pre-existing vendor rule runs."""
    category = ws.category("Resistors", default_symbol_ref="Device:R")
    manual = ws.part_with(category, ws.pinned("R_10k", _NOT_POLAR), name="a")
    vendor = ws.part_with(
        category, ws.pinned("R_V", _NOT_POLAR, source="snapeda"), name="b"
    )

    stream = io.StringIO()
    assert run_symbol_collapse(db, apply=True, stream=stream) == 1

    assert ws.config(manual).symbol_id is not None
    assert ws.config(vendor).symbol_id is None
    assert [r["rule"] for r in _rows(stream)] == [RULE_VENDOR_SYMBOL]


def test_dry_run_writes_nothing(ws: Lib, db):
    category, _ = _caps(ws)
    part_id = ws.part_with(category, ws.pinned("C_100n", _NOT_POLAR))

    assert run_symbol_collapse(db, apply=False, stream=io.StringIO()) == 1
    db.flush()
    assert ws.config(part_id).symbol_id is not None
    assert _audit(db, AUDIT_ACTION) == []


def test_apply_audits_the_rule_counts(ws: Lib, db):
    category, _ = _caps(ws)
    part_id = ws.part_with(category, ws.pinned("C_100n", _LOOSE))

    run_symbol_collapse(db, apply=True, stream=io.StringIO())

    [row] = _audit(db, AUDIT_ACTION)
    assert row.target_ids == [uuid.UUID(part_id)]
    assert f"{RULE_PLAIN_PASSIVE}=1" in row.comment


# ---------------------------------------------------------------------
# --archive-orphans
# ---------------------------------------------------------------------


def _orphan_estate(ws: Lib) -> dict[str, dict]:
    category, canonical = _caps(ws)
    freed = ws.pinned("C_100n", _NOT_POLAR)
    ws.part_with(category, freed, name="a")
    three = (("1", "~", "passive"), ("2", "~", "passive"), ("3", "G", "passive"))
    shared_used = ws.pinned("C_Feedthrough", three)
    ws.part_with(category, shared_used, name="b")
    stray = ws.pinned("OLD_THING", _NOT_POLAR)
    default_manual = ws.pinned("MY_DEFAULT", _NOT_POLAR)
    ws.hosted_category("Other", default_manual)
    unused_canonical = ws.pinned("LED", _DIODE, source="canonical")
    return {
        "canonical": canonical,
        "freed": freed,
        "used": shared_used,
        "stray": stray,
        "default_manual": default_manual,
        "unused_canonical": unused_canonical,
    }


def test_no_orphans_are_listed_without_the_flag(ws: Lib, db):
    _orphan_estate(ws)
    stream = io.StringIO()

    run_symbol_collapse(db, apply=False, stream=stream)

    assert WOULD_ARCHIVE not in stream.getvalue()


def test_dry_run_lists_orphans_including_the_ones_the_run_frees(ws: Lib, db):
    estate = _orphan_estate(ws)
    stream = io.StringIO()

    run_symbol_collapse(db, apply=False, archive_orphans=True, stream=stream)

    orphans = {r["symbol_id"] for r in _rows(stream) if r["action"] == WOULD_ARCHIVE}
    assert orphans == {estate["freed"]["id"], estate["stray"]["id"]}
    db.flush()
    assert ws.symbol_row(estate["freed"]).archived_at is None
    assert ws.symbol_row(estate["stray"]).archived_at is None
    assert _audit(db, ARCHIVE_AUDIT_ACTION) == []


def test_apply_archives_orphans_and_never_deletes(ws: Lib, db):
    estate = _orphan_estate(ws)

    run_symbol_collapse(db, apply=True, archive_orphans=True, stream=io.StringIO())

    assert ws.symbol_row(estate["freed"]).archived_at is not None
    assert ws.symbol_row(estate["stray"]).archived_at is not None
    for kept in ("canonical", "used", "default_manual", "unused_canonical"):
        assert ws.symbol_row(estate[kept]).archived_at is None, kept
    [audit] = _audit(db, ARCHIVE_AUDIT_ACTION)
    assert audit.target_type == "eda_symbol"
    assert set(audit.target_ids) == {
        uuid.UUID(estate["freed"]["id"]),
        uuid.UUID(estate["stray"]["id"]),
    }


def test_a_symbol_an_archived_part_still_points_at_is_not_an_orphan(ws: Lib, db):
    category = ws.category("Misc")
    symbol = ws.pinned("KEEP_ME", _NOT_POLAR)
    part_id = ws.part_with(category, symbol)
    assert ws.session.post(f"/api/parts/{part_id}/archive").status_code == 200

    run_symbol_collapse(db, apply=True, archive_orphans=True, stream=io.StringIO())

    assert ws.symbol_row(symbol).archived_at is None


def test_orphan_archiving_respects_the_workspace_flag(ws: Lib, other: Lib, db):
    mine = ws.pinned("STRAY", _NOT_POLAR)
    theirs = other.pinned("STRAY", _NOT_POLAR)

    run_symbol_collapse(
        db,
        apply=True,
        archive_orphans=True,
        workspace_id=ws.workspace_id,
        stream=io.StringIO(),
    )

    assert ws.symbol_row(mine).archived_at is not None
    assert other.symbol_row(theirs).archived_at is None


def test_candidates_still_never_cross_workspaces(ws: Lib, other: Lib, db):
    for tenant in (ws, other):
        category, _ = _caps(tenant)
        tenant.part_with(category, tenant.pinned("C_100n", _NOT_POLAR))

    candidates = collapse_candidates(db)

    assert {c.workspace_id for c in candidates} == {ws.workspace_id, other.workspace_id}
    for candidate in candidates:
        assert db.get(EdaSymbol, candidate.symbol_id).workspace_id == candidate.workspace_id


# ---------------------------------------------------------------------
# CLI wiring
# ---------------------------------------------------------------------


def test_archive_orphans_reaches_symbol_collapse() -> None:
    from app.cli.run_job import JOBS, _options_for, _parse_args

    options = _options_for(
        "symbol-collapse",
        _parse_args(["symbol-collapse", "--archive-orphans"]),
        JOBS,
    )

    assert options is not None
    assert options.archive_orphans is True


def test_archive_orphans_is_refused_for_another_job(capsys) -> None:
    from app.cli.run_job import JOBS, main

    def _unreachable():
        raise AssertionError("the flag check must run before any session is opened")

    exit_code = main(
        ["category-seed", "--archive-orphans"], jobs=JOBS, session_factory=_unreachable
    )

    assert exit_code == 2
    assert "--archive-orphans" in capsys.readouterr().err


def test_the_job_adapter_passes_the_flag_through(monkeypatch) -> None:
    from app.cli import run_job_operator
    from app.cli.run_job_options import JobOptions
    from app.domain.eda import symbol_collapse

    seen = {}

    def fake(db, **kwargs):
        seen.update(kwargs)
        return 0

    monkeypatch.setattr(symbol_collapse, "run_symbol_collapse", fake)
    run_job_operator.run_symbol_collapse_job(None, JobOptions(archive_orphans=True))

    assert seen["archive_orphans"] is True
