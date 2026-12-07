"""A part's `package` spec, reduced to the code a package map is keyed by.

Pure: no DB, no I/O, no app imports. Two consumers, one spelling — the
category package map stores its keys through `normalize`
(`categories/cad.py`), and `cad_defaults.py` looks a part up through
`candidates`, so a key and a spec meet as an equality match.

What the providers actually write into `package` (`spec_schema_tables`
maps DigiKey "Package / Case" and Mouser "Package"):

* a chip size with its metric twin — `0402 (1005 Metric)`, `0603 (1608
  metric)`. The imperial code is the key; the parenthesis is dropped.
* a list of aliases for one package — DigiKey's `DO-214AC, SMA` or
  `TO-236-3, SC-59, SOT-23-3`. Each alias is a candidate, in order.
* a plain code — `SOD-123F`, `SOT-23-5`, `MiniMELF`.

`candidates` returns every code a value could mean, most specific first,
and the resolver takes the first one the category maps. That is why a
comma list needs no table of every JEDEC alias: `DO-214AC, SMA` finds a
map entry for `SMA` without anyone teaching it that DO-214AC is SMA. The
small `_ALIASES` table only adds the KiCad-style name for the JEDEC
spellings that appear ALONE (`DO-214AC` with no `SMA` beside it).

Codes compare case-insensitively. The stored form is upper case, except
for the handful of codes KiCad spells in mixed case (`MiniMELF`), which
keep that spelling so the map reads the way the KiCad library does.
"""
from __future__ import annotations

import re

__all__ = ["MAX_LENGTH", "candidates", "normalize"]

# `category_package_footprints.package` is String(40).
MAX_LENGTH = 40

# `0402 (1005 Metric)` / `0402(1005metric)` / `01005 (0402 Metric)`. The
# imperial code is 4-6 digits: `01005` and `008004` are real chip sizes
# whose METRIC twin is spelled like a common imperial one (`0402`, `0201`),
# so the pair must never be split into two candidates.
_IMPERIAL_WITH_METRIC = re.compile(
    r"^(?P<code>\d{4,6})\s*\(?\s*\d{4,5}\s*metric\s*\)?$", re.IGNORECASE
)
# `1005 Metric` on its own: a metric chip code with no imperial twin.
_METRIC_ONLY = re.compile(r"^(?P<code>\d{4,5})\s*metric$", re.IGNORECASE)
# Any trailing parenthesis — `SMA (DO-214AC)` — whose content is a
# candidate of its own.
_PARENTHESIS = re.compile(r"^(?P<head>[^()]*?)\s*\((?P<inner>[^()]*)\)\s*$")
# Separators DigiKey and Mouser use between aliases of one package.
_ALIAS_SPLIT = re.compile(r"\s*[,;/]\s*")
_WHITESPACE = re.compile(r"\s+")

# EIA metric chip code -> imperial code. A metric code NOT in this table
# yields no candidate at all rather than itself: `2010 Metric` (imperial
# 0804) read as `2010` would pick the imperial-2010 footprint.
_METRIC_TO_IMPERIAL = {
    "0201": "008004",
    "0402": "01005",
    "0603": "0201",
    "1005": "0402",
    "1608": "0603",
    "2012": "0805",
    "3216": "1206",
    "3225": "1210",
    "4532": "1812",
    "5025": "2010",
    "5750": "2220",
    "6332": "2512",
    # Moulded tantalum case sizes (EIA 535BAAC), so a tantalum category
    # can map its A-E cases by the code DigiKey writes for them.
    "3528": "1411",
    "6032": "2312",
    "7343": "2917",
    "7360": "2924",
}

# JEDEC / vendor spellings -> the KiCad-style name, appended AFTER the
# value's own spelling so a map keyed on the JEDEC name still wins.
_ALIASES = {
    "DO-214AC": "SMA",
    "DO-214AA": "SMB",
    "DO-214AB": "SMC",
    "SOT-23-3": "SOT-23",
    "TO-236-3": "SOT-23",
    "TO-236AB": "SOT-23",
    "SOT-753": "SOT-23-5",
    "SC-74A": "SOT-23-5",
    "SOT-26": "SOT-23-6",
    "SC-74": "SOT-23-6",
    "SC-70": "SOT-323",
    "SC-70-3": "SOT-323",
    "SOT-323-3": "SOT-323",
    "SC-88": "SOT-363",
    "SC-70-6": "SOT-363",
    "SOT-363-6": "SOT-363",
    "SC-76": "SOD-323",
    "SC-90": "SOD-323",
    "SC-79": "SOD-523",
    "SOD-80": "MINIMELF",
    "LL-34": "MINIMELF",
    "DO-213AA": "MINIMELF",
    "DO-213AB": "MELF",
    "LL-41": "MELF",
}

# Stored spellings that are not plain upper case — how KiCad names them.
_DISPLAY = {
    "MINIMELF": "MiniMELF",
    "MICROMELF": "MicroMELF",
}


def _canonical(token: str) -> str | None:
    """One alias, cleaned to its stored form; None if nothing is left."""
    token = _WHITESPACE.sub(" ", token.strip()).strip(" .")
    if not token:
        return None
    match = _IMPERIAL_WITH_METRIC.match(token)
    if match:
        return match.group("code")
    match = _METRIC_ONLY.match(token)
    if match:
        return _METRIC_TO_IMPERIAL.get(match.group("code"))
    upper = token.upper()
    if len(upper) > MAX_LENGTH:
        return None
    return upper


def _display(code: str) -> str:
    return _DISPLAY.get(code, code)


def candidates(raw: str | None) -> tuple[str, ...]:
    """Every package code `raw` may mean, most specific first. Empty for
    a blank value.

    `"0402 (1005 Metric)"` -> `("0402",)`;
    `"DO-214AC, SMA"` -> `("DO-214AC", "SMA")`;
    `"SMA (DO-214AC)"` -> `("SMA", "DO-214AC")`.
    """
    if not raw or not raw.strip():
        return ()
    stripped = _WHITESPACE.sub(" ", raw.strip())
    if _IMPERIAL_WITH_METRIC.match(stripped) or _METRIC_ONLY.match(stripped):
        # A chip size, metric twin included — never split it further, and
        # never let the metric twin stand as a candidate of its own.
        whole = _canonical(stripped)
        return (whole,) if whole is not None else ()

    tokens: list[str] = []
    for part in _ALIAS_SPLIT.split(raw.strip()):
        match = _PARENTHESIS.match(part)
        if match and match.group("head"):
            inner = match.group("inner")
            head = match.group("head")
            # `0402 (1005 Metric)` inside a list stays one token.
            if _IMPERIAL_WITH_METRIC.match(part.strip()):
                tokens.append(part)
            else:
                tokens.extend((head, inner))
        else:
            tokens.append(part)

    out: list[str] = []
    for token in tokens:
        code = _canonical(token)
        if code is not None and code not in out:
            out.append(code)
    for code in list(out):
        alias = _ALIASES.get(code)
        if alias is not None and alias not in out:
            out.append(alias)
    return tuple(_display(code) for code in out)


def normalize(raw: str | None) -> str | None:
    """The single code a package-map KEY is stored as, or None for blank.

    A key is one package, so unlike `candidates` this does not split a
    list: `normalize("SOD-123F")` is `SOD-123F`, `normalize("0402 (1005
    Metric)")` is `0402`, `normalize("minimelf")` is `MiniMELF`.
    """
    if not raw or not raw.strip():
        return None
    code = _canonical(raw)
    return _display(code) if code is not None else None
