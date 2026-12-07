"""`domain/eda/package_code.py` — a `package` spec reduced to a map key.

Pure functions, so a table: what providers really write into `package`
on the left, the codes the category package map is looked up by on the
right. The resolver takes the FIRST candidate a category maps, so the
order of each tuple is part of the contract.
"""
from __future__ import annotations

import pytest

from app.domain.eda import package_code


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        # Chip sizes with their metric twin (DigiKey / Mouser spellings).
        ("0402 (1005 Metric)", ("0402",)),
        ("0603 (1608 metric)", ("0603",)),
        ("0805(2012Metric)", ("0805",)),
        ("  1206 (3216 Metric) ", ("1206",)),
        ("0402", ("0402",)),
        # A metric code alone becomes the imperial one.
        ("1005 Metric", ("0402",)),
        ("6332 metric", ("2512",)),
        # 01005 / 008004: the metric twin is spelled like imperial 0402 /
        # 0201 and must never become a candidate of its own.
        ("01005 (0402 Metric)", ("01005",)),
        ("008004 (0201 Metric)", ("008004",)),
        ("0402 Metric", ("01005",)),
        ("0201 metric", ("008004",)),
        # A metric code the table does not know yields nothing, not itself.
        ("2010 Metric", ()),
        ("01005 (0402 Metric), Something", ("01005", "SOMETHING")),
        # Tantalum cases come through the same table.
        ("1411 (3528 Metric)", ("1411",)),
        ("7343 Metric", ("2917",)),
        # Plain codes stay, upper-cased; KiCad's mixed-case ones keep it.
        ("SOD-123F", ("SOD-123F",)),
        ("sod-123f", ("SOD-123F",)),
        ("SOT-23-5", ("SOT-23-5",)),
        ("MiniMELF", ("MiniMELF",)),
        ("minimelf", ("MiniMELF",)),
        # DigiKey alias lists: each alias, in order, then KiCad names.
        ("DO-214AC, SMA", ("DO-214AC", "SMA")),
        ("TO-236-3, SC-59, SOT-23-3", ("TO-236-3", "SC-59", "SOT-23-3", "SOT-23")),
        ("SC-74A, SOT-753", ("SC-74A", "SOT-753", "SOT-23-5")),
        ("6-TSSOP, SC-88, SOT-363", ("6-TSSOP", "SC-88", "SOT-363")),
        # A parenthesised alias.
        ("SMA (DO-214AC)", ("SMA", "DO-214AC")),
        # A JEDEC name alone still reaches the KiCad name.
        ("DO-214AC", ("DO-214AC", "SMA")),
        ("SOD-80", ("SOD-80", "MiniMELF")),
        ("DO-213AB", ("DO-213AB", "MELF")),
        # Blank values have no candidates.
        ("", ()),
        ("   ", ()),
        (None, ()),
    ],
)
def test_candidates(raw, expected):
    assert package_code.candidates(raw) == expected


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("0402 (1005 Metric)", "0402"),
        ("0402", "0402"),
        ("1608 Metric", "0603"),
        ("SOD-123F", "SOD-123F"),
        ("sot-23", "SOT-23"),
        ("minimelf", "MiniMELF"),
        ("CP_EIA-3216", "CP_EIA-3216"),
        ("", None),
        (None, None),
        ("X" * 41, None),
    ],
)
def test_normalize(raw, expected):
    assert package_code.normalize(raw) == expected


def test_a_stored_key_matches_the_spec_it_was_written_for():
    """The map stores `normalize(key)` and the resolver compares
    `candidates(spec)` case-insensitively — the two must meet."""
    for key, spec in [
        ("0402", "0402 (1005 Metric)"),
        ("SMA", "DO-214AC, SMA"),
        ("MiniMELF", "SOD-80"),
        ("SOT-23", "SOT-23-3"),
    ]:
        stored = package_code.normalize(key)
        assert stored.upper() in {c.upper() for c in package_code.candidates(spec)}
