"""When a part's own symbol may give way to its category's hosted default.

The pin-reading half of the `symbol-collapse` job (plan Phase 3, item 8).
It answers one question for one part: is the symbol the part carries a
plain passive symbol that the category's hosted default draws just as
well? Two rules say yes:

* ``identical_pins`` — the pin set (number, name, electrical type) of
  the part's symbol equals the default's, whatever either is called.
* ``plain_passive`` — the part's symbol has exactly two pins and a name
  matching ``^(C|R|L|D|LED|FB)_``; the default has two pins too, with the
  same numbers and the same names. Electrical types are not compared on
  this rule: vendor symbols mark a resistor's pins `unspecified` or
  `passive` at random and that changes nothing in a netlist.

**Polarised and non-polarised are never mixed.** Before either rule
counts, both symbols are classed as polarised or not, and the classes
must agree. A symbol is polarised when one of its pins is named `+`,
`-`, `A` or `K`, or its name says so (`Polarized`, `Pol`, `Elec`, `Tant`,
`CP_`). The pin-name comparison would catch most of it on its own; the
name check is there because KiCad's own `C_Polarized` names both pins
`~`, so the pins of a polarised and a plain capacitor are identical.

A pin is unnamed when its name is empty, `~` or its own number; unnamed
pins compare equal to each other. Pins of a De Morgan alternate body
style are ignored, the same as `pin_pad.py` does. A derived (`extends`)
symbol, an unreadable file or one past `MAX_PINS` reads as "pins unknown"
and never collapses.
"""
from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from uuid import UUID

from app.domain.eda import sexpr, storage

__all__ = [
    "CANONICAL_PIN_ONE",
    "MAX_PINS",
    "POLAR_NAME",
    "PLAIN_PASSIVE_NAME",
    "RULE_IDENTICAL_PINS",
    "RULE_PLAIN_PASSIVE",
    "PinSet",
    "Verdict",
    "is_polarised",
    "judge",
    "pin_one_is_canonical",
    "pins_of_entry",
    "read_pins",
]

RULE_IDENTICAL_PINS = "identical_pins"
RULE_PLAIN_PASSIVE = "plain_passive"

PLAIN_PASSIVE_NAME = re.compile(r"^(C|R|L|D|LED|FB)_")
_POLAR_NAME = re.compile(r"polar|(^|_)pol($|_)|elec|tant|^CP($|_)", re.IGNORECASE)
_POLAR_PINS = frozenset({"+", "-", "A", "K"})
#: A name that says "polarised" (`C_Polarized`, `CP_…`, `…Tant…`).
POLAR_NAME = _POLAR_NAME
#: Pin 1 of a polarised two-terminal symbol drawn the KiCad way: the
#: cathode (diode, LED) or + (capacitor). KiCad's footprints mark pad 1.
CANONICAL_PIN_ONE = frozenset({"K", "+"})
_UNIT_SUFFIX = re.compile(r"_(\d+)_(\d+)$")

#: A symbol with more pins than this is not a passive and is not worth
#: parsing further; it reads as "pins unknown".
MAX_PINS = 512

#: (number, name, electrical type), name as written in the file.
Pin = tuple[str, str, str]
PinSet = frozenset[Pin]


@dataclass(frozen=True)
class Verdict:
    """`rule` when the part's symbol may be cleared, else why not."""

    rule: str | None
    reason: str = ""


def _child(node: list, name: str) -> list | None:
    return next((c for c in node if isinstance(c, list) and sexpr.head(c) == name), None)


def _pin(node: list) -> Pin | None:
    number = _child(node, "number")
    if number is None or len(number) < 2 or not str(number[1]).strip():
        return None
    name = _child(node, "name")
    kind = str(node[1]) if len(node) > 1 and isinstance(node[1], str) else ""
    pin_name = str(name[1]).strip() if name is not None and len(name) > 1 else ""
    return (str(number[1]).strip(), pin_name, kind)


def _style(sub_symbol: list) -> int:
    match = _UNIT_SUFFIX.search(str(sub_symbol[1])) if len(sub_symbol) > 1 else None
    return int(match[2]) if match else 0


def _pin_nodes(node: list) -> Iterable[list]:
    for child in node:
        if not isinstance(child, list):
            continue
        head = sexpr.head(child)
        if head == "pin":
            yield child
        elif head == sexpr.SYMBOL_ROOT and _style(child) in (0, 1):
            yield from (g for g in child if isinstance(g, list) and sexpr.head(g) == "pin")


def pins_of_entry(node: list) -> PinSet | None:
    """The pin set of one `(symbol …)` entry, or None when unknowable."""
    if _child(node, "extends") is not None:
        return None
    pins: set[Pin] = set()
    for pin_node in _pin_nodes(node):
        pin = _pin(pin_node)
        if pin is not None:
            pins.add(pin)
        if len(pins) > MAX_PINS:
            return None
    return frozenset(pins)


def read_pins(workspace_id: UUID, sha256: str) -> PinSet | None:
    """The pin set of a hosted symbol file, or None when it cannot be read."""
    ext = storage.EXT_BY_KIND[storage.SYMBOL_KIND]
    try:
        with open(storage.path_for(workspace_id, f"{sha256}.{ext}"), encoding="utf-8") as fh:
            found = sexpr.entries(fh.read())
    except (OSError, ValueError):  # SexprError is a ValueError
        return None
    return pins_of_entry(found[0][1]) if found else None


def _norm(number: str, name: str) -> str:
    name = name.strip()
    return "" if name in ("", "~", number) else name.upper()


def _names(pins: PinSet) -> dict[str, str] | None:
    """number -> normalised name; None when a number repeats with two names."""
    out: dict[str, str] = {}
    for number, name, _kind in pins:
        norm = _norm(number, name)
        if out.setdefault(number, norm) != norm:
            return None
    return out


def _polarised(name: str, pins: PinSet) -> bool:
    if _POLAR_NAME.search(name):
        return True
    return any(_norm(number, pin_name) in _POLAR_PINS for number, pin_name, _ in pins)


def is_polarised(name: str, pins: PinSet) -> bool:
    """Whether a symbol is polarised, by its name or its pin names."""
    return _polarised(name, pins)


def pin_one_is_canonical(pins: PinSet) -> bool:
    """Whether pin 1 is named the cathode / + (`CANONICAL_PIN_ONE`)."""
    names = _names(pins)
    return names is not None and names.get("1") in CANONICAL_PIN_ONE


def judge(
    *,
    name: str,
    pins: PinSet | None,
    default_name: str,
    default_pins: PinSet | None,
) -> Verdict:
    """Whether the part's symbol (`name`, `pins`) may give way to the default."""
    if default_pins is None:
        return Verdict(None, "the category default symbol's pins cannot be read")
    if pins is None:
        return Verdict(None, "the part's symbol pins cannot be read")
    if _polarised(name, pins) != _polarised(default_name, default_pins):
        return Verdict(
            None,
            "polarised vs non-polarised: the symbol and the category default disagree",
        )
    if pins == default_pins:
        return Verdict(RULE_IDENTICAL_PINS)
    if len(pins) != 2 or not PLAIN_PASSIVE_NAME.match(name):
        return Verdict(
            None,
            "not a plain 2-pin passive symbol and its pins differ from the category default",
        )
    if len(default_pins) != 2:
        return Verdict(None, "the category default is not a 2-pin symbol")
    mine, theirs = _names(pins), _names(default_pins)
    if mine is None or mine != theirs:
        return Verdict(None, "pin numbers or pin names differ from the category default")
    return Verdict(RULE_PLAIN_PASSIVE)
