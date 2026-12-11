"""`domain/parts/name_roles.py` — does a part name carry a project role?

One detector, two users: the `part-rename --strip-role` job (which
renames on `role` and only lists `review`) and the create/update
enforcement (which refuses `role` with 422 `part.name_has_role`). The
table below is the contract for both. Pure functions, no database.

The bias is conservative on purpose. A false `role` renames a part in
bulk or refuses a legitimate name; a false `clean` only leaves one prose
name in the catalogue for the next run. So hyphenated MPNs and generic
descriptions must come out `clean`, and anything the rules cannot
decide comes out `review`, never `role`.
"""
from __future__ import annotations

import pytest

from app.domain.parts.name_roles import detect_role, generic_mpn_name

# (name, mpn, verdict, rule, role)
CASES: list[tuple[str, str | None, str, str, str]] = [
    # --- prod examples: role after " - " behind a spec head -------------
    (
        "1M 1% - Return-node bias and servo sense",
        "CRCW04021M00FKED",
        "role",
        "separator",
        "Return-node bias and servo sense",
    ),
    ("100 nF 50V X7R - decoupling", None, "role", "separator", "decoupling"),
    (
        "1k 1% 0402 - TL431 ref low-Z filter R",
        "RC0402FR-071KL",
        "role",
        "separator",
        "TL431 ref low-Z filter R",
    ),
    # --- role after " - " behind the MPN (and en/em dashes) -------------
    (
        "STM32F103C8T6 - Servo integrator",
        "STM32F103C8T6",
        "role",
        "separator",
        "Servo integrator",
    ),
    ("RC0603FR-0710KL – pull-up", "RC0603FR-0710KL", "role", "separator", "pull-up"),
    # --- "for <project>" --------------------------------------------------
    ("10k 0402 pull-up for I2C", None, "role", "for_project", "pull-up for I2C"),
    ("AMS1117-3.3 LDO for servo board", "AMS1117-3.3", "role", "for_project",
     "for servo board"),
    # --- designators -------------------------------------------------------
    ("10k 0402 R12", None, "role", "designator", "R12"),
    ("BAT54 D3", "BAT54", "role", "designator", "D3"),
    ("100nF 0402 C3, C4", None, "role", "designator", "C3, C4"),
    ("Boost TPS61022 U3", None, "review", "designator", "U3"),
    # --- net names ---------------------------------------------------------
    ("AMS1117-3.3 VCC_3V3", "AMS1117-3.3", "role", "net_name", "VCC_3V3"),
    # --- text after the spec tokens ----------------------------------------
    ("100nF 50V X7R 0402 decoupling", None, "role", "text_after_specs", "decoupling"),
    ("4k7 1% feedback divider", None, "role", "text_after_specs",
     "feedback divider"),
    ("STM32G071 bypass", "STM32G071", "role", "role_word", "bypass"),
    # --- clean: hyphenated MPNs ----------------------------------------------
    ("RC0603FR-0710KL", "RC0603FR-0710KL", "clean", "", ""),
    ("RC0603FR-0710KL", None, "clean", "", ""),
    ("ESP32-S3-WROOM-1-N8R8", "ESP32-S3-WROOM-1-N8R8", "clean", "", ""),
    ("LM358-N", None, "clean", "", ""),
    # --- clean: MPN + a short generic function ----------------------------------
    ("TPS61022RWUR boost converter", "TPS61022RWUR", "clean", "", ""),
    ("BLM18PG221SN1D ferrite bead EMI filter", "BLM18PG221SN1D", "clean", "", ""),
    ("TPD2E2U06 ESD protection", "TPD2E2U06", "clean", "", ""),
    # --- clean: canonical / generic descriptions --------------------------------
    ("R 1 MΩ 1% 0402", "CRCW04021M00FKED", "clean", "", ""),
    ("C 100 nF 50 V X7R 0402", None, "clean", "", ""),
    ("C 10 pF 50 V C0G 0402", None, "clean", "", ""),
    ("10 µF 25 V X5R 0805 ceramic", None, "clean", "", ""),
    ("R10 1% 2512", None, "clean", "", ""),
    ("Pin header 2x5 2.54 mm", None, "clean", "", ""),
    ("USB-C receptacle - 16 pin", None, "clean", "", ""),
    ("Header 2x5 - 2.54mm SMD", None, "clean", "", ""),
    ("X2 capacitor 100nF 275VAC", None, "clean", "", ""),
    ("MOSFET N-channel 30V SOT-23", None, "clean", "", ""),
    ("AEC-Q101 diode SOD-123", None, "clean", "", ""),
    ("M3 screw 6 mm", None, "clean", "", ""),
    ("Return-node bias resistor", None, "clean", "", ""),
    ("", None, "clean", "", ""),
    # --- review: the rules cannot decide -----------------------------------------
    ("Header - main board", None, "review", "separator", "main board"),
    ("Bracket for enclosure", None, "review", "for_project", "for enclosure"),
    ("10uF 25V 0805 Samsung", None, "review", "text_after_specs", "Samsung"),
    ("Transistor D882", None, "review", "designator", "D882"),
    ("7805 +5V regulator", None, "review", "net_name", "+5V"),
    # --- review: a designator / net shape with no identity head -----------------
    # Board revisions and model names look like designators; a footprint
    # name looks like a net. Without an MPN or a spec run in front, the
    # shape alone never renames a part or refuses a name.
    ("Arduino Uno R3", "A000066", "review", "designator", "R3"),
    ("Wemos D1 mini", None, "review", "designator", "D1"),
    ("ESP32 C3 SuperMini", None, "review", "designator", "C3"),
    ("STM32 F4 Discovery", None, "review", "designator", "F4"),
    ("C_0402 100nF", None, "review", "net_name", "C_0402"),
]


@pytest.mark.parametrize(("name", "mpn", "verdict", "rule", "role"), CASES)
def test_detect_role_table(name, mpn, verdict, rule, role):
    finding = detect_role(name, mpn)
    assert (finding.verdict, finding.rule, finding.role) == (verdict, rule, role)


@pytest.mark.parametrize(
    "name",
    [
        # Each would have taken ~2^40 regex steps through the old package
        # pattern `(?:-?[0-9A-Z]+)*`, freezing the single API worker.
        "SOT" + "1" * 40 + "!",
        "QFN" + "A" * 60 + "b",
        "10k " + "SOT" + "2" * 120 + "x",
        ("SOT" + "9" * 30 + "! ") * 8,
        "R" * 299 + "!",
    ],
)
def test_adversarial_names_are_classified_in_well_under_100_ms(name):
    import time

    started = time.perf_counter()
    detect_role(name, None)
    detect_role(name, "X")
    assert time.perf_counter() - started < 0.1


def test_package_tokens_still_read_as_specs():
    for token in ("SOT-23", "SOT-23-5", "SOT23", "QFN32-5X5", "TO-220AB", "SOIC-8"):
        assert detect_role(f"10k 1% {token}", None).verdict == "clean", token


def test_a_clean_finding_has_no_role_text():
    finding = detect_role("TPS61022RWUR", "TPS61022RWUR")
    assert finding.is_role is False
    assert finding.role == ""


@pytest.mark.parametrize(
    ("name", "mpn", "expected"),
    [
        # The generic function survives; the role does not.
        ("AMS1117-3.3 LDO for servo board", "AMS1117-3.3", "AMS1117-3.3 LDO"),
        ("TPS61022RWUR boost converter - servo rail", "TPS61022RWUR",
         "TPS61022RWUR boost converter"),
        # Nothing generic left in front of the role: the bare MPN.
        ("STM32F103C8T6 - Servo integrator", "STM32F103C8T6", "STM32F103C8T6"),
        ("BAT54 D3", "BAT54", "BAT54"),
        # A spec head is not a name; the MPN is.
        ("1M 1% - Return-node bias", "CRCW04021M00FKED", "CRCW04021M00FKED"),
        # No MPN, no name to fall back to.
        ("100 nF 50V X7R - decoupling", None, None),
    ],
)
def test_generic_mpn_name(name, mpn, expected):
    assert generic_mpn_name(detect_role(name, mpn), mpn) == expected
