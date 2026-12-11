"""Which seed LEAF a part filed under a seed ROOT belongs in.

Pure: no DB, no I/O. The `category-refine` job (`refine.py`) feeds it a
root's name, the part's stored provider description and a few of its
canonical specs, and gets back a leaf name, an ambiguity, or nothing.

The class vocabulary is not restated here. The modifier words that pick a
capacitor's dielectric and a diode's type are `spec_schema_tables.
REFINEMENT_RULES`, and the slug each one lands on is turned into a seed
leaf through `spec_category_map.CATEGORY_PATH_FOR_SLUG` — the same table
provider import files new parts with. What this module adds is only what
those two cannot know:

* **Distributor shorthand.** DigiKey descriptions are terse part strings
  ("CAP CER 0.1UF 50V X7R 0402", "CAP ALUM 100UF 25V"), so `cer`, `alum`,
  `tant` and the ceramic dielectric codes are expanded into the words the
  refinement rules already know.
* **Leaves the schema has no slug for.** Ferrite bead, common-mode choke,
  power inductor, rectifier, and the N/P split of MOSFETs and BJTs.
* **Spec evidence.** A `vz` row is a zener, a `ripple_current` row an
  electrolytic, an `fet_type` of "N-Channel" an N-MOSFET.

Unlike provider import, which takes the first matching rule, a part here
is moved only when ALL the evidence agrees on one leaf. Two leaves is an
ambiguity: the part stays put and the report says which two and why. A
wrong category is worse than a coarse one — the root still renders.
"""
from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass

from app.domain.categories.seed_tables import SEED_CATEGORIES
from app.domain.parts.spec_category_map import CATEGORY_PATH_FOR_SLUG
from app.domain.parts.spec_class import component_class_for
from app.domain.parts.spec_schema_tables import REFINEMENT_RULES

__all__ = [
    "DESCRIPTION_SPEC_KEYS",
    "PARAMETRIC_CLASSES",
    "Refinement",
    "SPEC_KEY_LEAF_KEYS",
    "refine",
    "seed_leaves",
]

# Distributor abbreviations -> the word `REFINEMENT_RULES` knows.
_SHORTHAND: Mapping[str, str] = {
    "cer": "ceramic",
    "mlcc": "ceramic",
    "alum": "aluminum",
    "elec": "electrolytic",
    "elko": "electrolytic",
    "tant": "tantalum",
    "pet": "polyester",
    "pp": "polypropylene",
}

# EIA ceramic dielectric classes: only an MLCC carries one.
_CERAMIC_DIELECTRICS = frozenset({
    "c0g", "cog", "np0", "npo", "u2j", "x5r", "x6s", "x6t", "x7r", "x7s",
    "x7t", "x8l", "x8r", "y5v", "z5u",
})

# Phrases a word tokenizer would split, rewritten to one token first.
_PHRASES: tuple[tuple[re.Pattern[str], str], ...] = (
    # A complementary pair ("N/P-CH", "N+P-Channel") is both channels.
    (re.compile(r"\bn\s*[/+&]\s*p[- ]?ch(?:annel)?\b"), " nchannel pchannel "),
    (re.compile(r"\bn[- ]?ch(?:annel)?\b"), " nchannel "),
    (re.compile(r"\bp[- ]?ch(?:annel)?\b"), " pchannel "),
    (re.compile(r"\bcommon[- ]mode\b"), " commonmode "),
)

_TOKEN_RE = re.compile(r"[a-z0-9]+")

# Leaves no schema slug names, per seed root: (words, leaf name).
_EXTRA_LEAF_RULES: Mapping[str, tuple[tuple[frozenset[str], str], ...]] = {
    "inductors": (
        (frozenset({"ferrite", "bead", "beads"}), "Ferrite bead"),
        (frozenset({"commonmode", "cmc"}), "Common-mode choke"),
    ),
    "transistors": (
        (frozenset({"npn"}), "BJT NPN"),
        (frozenset({"pnp"}), "BJT PNP"),
        (frozenset({"nchannel"}), "MOSFET N"),
        (frozenset({"pchannel"}), "MOSFET P"),
    ),
}

# Weaker words: consulted only when no rule above named a leaf, so a
# "Schottky Diodes & Rectifiers" is a Schottky, not an ambiguity.
_FALLBACK_LEAF_RULES: Mapping[str, tuple[tuple[frozenset[str], str], ...]] = {
    "inductors": ((frozenset({"power"}), "Power"),),
    "diodes": ((frozenset({"rectifier", "rectifiers", "recovery", "purp"}), "Rectifier"),),
}

# A canonical spec key whose mere PRESENCE says which leaf the part is.
_SPEC_KEY_LEAVES: Mapping[str, Mapping[str, str]] = {
    "capacitors": {"ripple_current": "Electrolytic", "lifetime": "Electrolytic"},
    "diodes": {
        "vz": "Zener",
        "v_reverse_standoff": "TVS",
        "v_clamping": "TVS",
        "power_peak_pulse": "TVS",
        "color": "LED",
        "wavelength": "LED",
        "luminous_intensity": "LED",
    },
}

#: Every key `_SPEC_KEY_LEAVES` reads, so the job loads only those rows.
SPEC_KEY_LEAF_KEYS: tuple[str, ...] = tuple(
    dict.fromkeys(key for leaves in _SPEC_KEY_LEAVES.values() for key in leaves)
)

#: Canonical spec keys whose VALUE is read like description text: a
#: `dielectric` of X7R, a `diode_type` of "Schottky", an `fet_type` of
#: "N-Channel".
DESCRIPTION_SPEC_KEYS: tuple[str, ...] = (
    "dielectric",
    "diode_type",
    "fet_type",
    "transistor_type",
)

#: Classes whose parts take their footprint from the `package` spec
#: (plan, "Which classes are parametric"). The gap list is their parts
#: with no usable `package`.
PARAMETRIC_CLASSES: frozenset[str] = frozenset({
    "resistor", "capacitor", "inductor", "diode", "led", "fuse", "crystal",
})


@dataclass(frozen=True)
class Refinement:
    """The verdict for one part. `leaf` is set only when unambiguous."""

    leaf: str | None
    rule: str
    reason: str


def _tokens(text: str) -> list[tuple[str, str]]:
    """`(word, as written)` pairs; shorthand adds its expansion, credited
    to the token that was actually in the text."""
    lowered = text.lower()
    for pattern, replacement in _PHRASES:
        lowered = pattern.sub(replacement, lowered)
    out: list[tuple[str, str]] = []
    for token in _TOKEN_RE.findall(lowered):
        out.append((token, token))
        if token in _SHORTHAND:
            out.append((_SHORTHAND[token], token))
        if token in _CERAMIC_DIELECTRICS:
            out.append(("ceramic", token))
    return out


def seed_leaves(root: str) -> tuple[str, ...]:
    """The leaf names `category-seed` creates under seed root `root`."""
    return tuple(
        seed.name
        for seed in SEED_CATEGORIES
        if seed.parent is not None and seed.parent.lower() == root.lower()
    )


def _slug_leaves(root: str) -> tuple[tuple[frozenset[str], str], ...]:
    """`REFINEMENT_RULES` for the root's class, as (words, leaf name).

    Only slugs whose category path is a real seed leaf of this root: the
    transistor slugs stop at "Transistors / MOSFET", which the seed does
    not create (the N/P split is in `_EXTRA_LEAF_RULES`).
    """
    leaves = {name.lower(): name for name in seed_leaves(root)}
    component_class = component_class_for(root)
    rules: list[tuple[frozenset[str], str]] = []
    for words, slug in REFINEMENT_RULES.get(component_class or "", ()):
        head, _, leaf = CATEGORY_PATH_FOR_SLUG.get(slug, "").partition(" / ")
        if head.lower() == root.lower() and leaf.lower() in leaves:
            rules.append((words, leaves[leaf.lower()]))
    return tuple(rules)


def _word_hits(
    rules: Iterable[tuple[frozenset[str], str]], sources: Iterable[tuple[str, str]]
) -> dict[str, str]:
    """leaf -> the first piece of evidence naming it."""
    hits: dict[str, str] = {}
    for label, text in sources:
        tokens = _tokens(text)
        for words, leaf in rules:
            shown = next((seen for word, seen in tokens if word in words), None)
            if shown is not None:
                hits.setdefault(leaf, f"{label}:{shown}")
    return hits


def refine(
    root: str, *, description: str | None, specs: Mapping[str, str]
) -> Refinement:
    """The leaf of seed root `root` this part belongs in, if certain.

    `specs` is the part's canonical `key -> value` rows. Only
    `DESCRIPTION_SPEC_KEYS` values and `_SPEC_KEY_LEAVES` keys are read.
    """
    key = root.lower()
    sources = [("description", description or "")] + [
        (f"spec {name}", specs[name]) for name in DESCRIPTION_SPEC_KEYS if specs.get(name)
    ]
    hits = _word_hits(_slug_leaves(root) + _EXTRA_LEAF_RULES.get(key, ()), sources)
    for spec_key, leaf in _SPEC_KEY_LEAVES.get(key, {}).items():
        if specs.get(spec_key):
            hits.setdefault(leaf, f"spec {spec_key}")
    if not hits:
        hits = _word_hits(_FALLBACK_LEAF_RULES.get(key, ()), sources)
    if len(hits) == 1:
        leaf, rule = next(iter(hits.items()))
        return Refinement(leaf=leaf, rule=rule, reason="")
    if hits:
        named = "; ".join(f"{leaf} ({rule})" for leaf, rule in sorted(hits.items()))
        return Refinement(leaf=None, rule="", reason=f"ambiguous: {named}")
    return Refinement(leaf=None, rule="", reason="no rule matched the description or specs")
