"""One rule for every CSV a spreadsheet may open: no cell starts a formula.

Operator-job reports carry user-supplied free text (part names, MPNs,
descriptions, category names, hosted CAD entry names) and the runbooks
tell a human to read them before `--apply`. Excel and LibreOffice run a
cell that starts with one of `FORMULA_LEADERS` as a formula, so such a
cell is prefixed with an apostrophe. Same set and same mitigation as the
frontend's CSV export (`web/src/components/DataTable.tsx`), kept
identical on purpose: one rule, every exporter.

Two things are left alone:

* a plain number (`-0.05`, `+3`): it cannot carry a formula and a
  report's deltas must stay numbers;
* columns a writer names as `verbatim`: the recovery copy of text a job
  overwrites, where a glued-on apostrophe would corrupt the very value
  the report exists to preserve. `csv` still quotes them per RFC 4180
  and the runbooks say to read those files as text.
"""
from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

__all__ = ["FORMULA_LEADERS", "neutralise", "safe_row"]

# First characters Excel and LibreOffice read as the start of a formula.
FORMULA_LEADERS = frozenset("=+-@\t\r")


# `float()` is too generous here: it also accepts "-inf", "+nan" and
# "1_0", none of which is a number a report writes.
_PLAIN_NUMBER = re.compile(r"[+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?")


def _is_plain_number(cell: str) -> bool:
    return _PLAIN_NUMBER.fullmatch(cell) is not None


def neutralise(cell: str) -> str:
    """`cell`, apostrophe-prefixed when a spreadsheet would run it."""
    if cell[:1] not in FORMULA_LEADERS or _is_plain_number(cell):
        return cell
    return f"'{cell}"


def safe_row(
    row: Mapping[str, Any], *, verbatim: frozenset[str] = frozenset()
) -> dict[str, Any]:
    """A copy of a `DictWriter` row with every text cell neutralised.

    Non-string cells (numbers, None) pass through unchanged, and so do
    the columns named in `verbatim`.
    """
    return {
        key: neutralise(value)
        if isinstance(value, str) and key not in verbatim
        else value
        for key, value in row.items()
    }
