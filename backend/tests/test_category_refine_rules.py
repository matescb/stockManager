"""`categories/refine_rules.py` — which seed leaf a root-filed part belongs in.

Pure, so no database: the descriptions below are the shapes DigiKey and
Mouser actually write. The pinned rule is that a part moves only when
every piece of evidence names the SAME leaf.
"""
from __future__ import annotations

import pytest

from app.domain.categories.refine_rules import refine, seed_leaves


@pytest.mark.parametrize(
    ("root", "description", "leaf"),
    [
        ("Capacitors", "CAP CER 0.1UF 50V X7R 0402", "Ceramic"),
        ("Capacitors", "Multilayer Ceramic Capacitors MLCC - SMD/SMT 50V 0.1uF", "Ceramic"),
        ("Capacitors", "CAP ALUM 100UF 20% 25V SMD", "Electrolytic"),
        ("Capacitors", "Aluminum Electrolytic Capacitors - SMD 25V 100uF", "Electrolytic"),
        ("Capacitors", "CAP TANT 10UF 16V 10% 1206", "Tantalum"),
        ("Capacitors", "CAP FILM 0.1UF 10% 63VDC RADIAL", "Film"),
        ("Diodes", "DIODE SCHOTTKY 40V 1A SOD123", "Schottky"),
        ("Diodes", "Schottky Diodes & Rectifiers 40V 1A", "Schottky"),
        ("Diodes", "DIODE ZENER 5.1V 500MW SOD123", "Zener"),
        ("Diodes", "TVS DIODE 5VWM 9.2VC SOD323", "TVS"),
        ("Diodes", "ESD Suppressors / TVS Diodes", "TVS"),
        ("Diodes", "LED RED CLEAR 0603 SMD", "LED"),
        ("Diodes", "DIODE GEN PURP 100V 200MA SOD323", "Rectifier"),
        ("Inductors", "FERRITE BEAD 600 OHM 0603 1LN", "Ferrite bead"),
        ("Inductors", "CMC 100UH 2A 2LN SMD", "Common-mode choke"),
        ("Inductors", "Common Mode Chokes / Filters 2LN", "Common-mode choke"),
        ("Inductors", "Power Inductors - SMD 4.7uH 2.1A", "Power"),
        ("Transistors", "MOSFET N-CH 60V 300MA SOT23-3", "MOSFET N"),
        ("Transistors", "MOSFET P-CH 20V 4A SOT23", "MOSFET P"),
        ("Transistors", "TRANS NPN 40V 0.2A SOT23", "BJT NPN"),
        ("Transistors", "TRANS PNP 40V 0.2A SOT23", "BJT PNP"),
    ],
)
def test_description_picks_the_leaf(root, description, leaf):
    verdict = refine(root, description=description, specs={})
    assert verdict.leaf == leaf, verdict
    assert verdict.rule.startswith("description:")
    assert leaf in seed_leaves(root)


@pytest.mark.parametrize(
    ("root", "specs", "leaf", "rule"),
    [
        ("Capacitors", {"dielectric": "X7R"}, "Ceramic", "spec dielectric:x7r"),
        (
            "Capacitors",
            {"dielectric": "Polypropylene (PP)"},
            "Film",
            "spec dielectric:polypropylene",
        ),
        ("Capacitors", {"ripple_current": "1.2 A"}, "Electrolytic", "spec ripple_current"),
        ("Diodes", {"vz": "5.1 V"}, "Zener", "spec vz"),
        ("Diodes", {"diode_type": "Schottky"}, "Schottky", "spec diode_type:schottky"),
        ("Diodes", {"color": "Red"}, "LED", "spec color"),
        ("Transistors", {"fet_type": "N-Channel"}, "MOSFET N", "spec fet_type:nchannel"),
    ],
)
def test_spec_evidence_picks_the_leaf(root, specs, leaf, rule):
    verdict = refine(root, description=None, specs=specs)
    assert (verdict.leaf, verdict.rule) == (leaf, rule)


def test_disagreeing_evidence_is_ambiguous_and_names_both_leaves():
    verdict = refine("Capacitors", description="CAP FILM 1UF 63V", specs={"dielectric": "X7R"})
    assert verdict.leaf is None
    assert "Ceramic" in verdict.reason and "Film" in verdict.reason
    assert verdict.reason.startswith("ambiguous")


def test_a_dual_n_and_p_mosfet_stays_put():
    verdict = refine("Transistors", description="MOSFET N/P-CH 20V 1A SOT363", specs={})
    assert verdict.leaf is None and "ambiguous" in verdict.reason


def test_nothing_recognisable_stays_put():
    verdict = refine("Capacitors", description="CAP 100UF 25V", specs={})
    assert verdict.leaf is None
    assert verdict.reason == "no rule matched the description or specs"


def test_a_root_without_seed_leaves_never_refines():
    assert seed_leaves("Resistors") == ()
    assert refine("Resistors", description="RES CER 10K", specs={}).leaf is None


def test_transistor_slug_paths_that_are_not_seed_leaves_are_ignored():
    """`CATEGORY_PATH_FOR_SLUG` stops at "Transistors / MOSFET", which the
    seed never creates; a MOSFET must not be ambiguous against it."""
    verdict = refine("Transistors", description="MOSFET N-CH 30V", specs={})
    assert verdict.leaf == "MOSFET N"
