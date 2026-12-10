"""DataMatrix (ECC 200) sizing — pure helpers for the ``datamatrix`` element.

The vendored driver's :class:`~app.domain.printing.cab_squix.Barcode2D` already
speaks DataMatrix (``type="DATAMATRIX"``, cab JScript manual §4.2.12); this
module only decides the ``+options`` string and refuses a fixed symbol size
that cannot hold the payload.

Why refuse instead of letting the printer decide
------------------------------------------------
With ``+ROWSx+COLSx`` the printer draws exactly that symbol. A payload too long
for it is "invalid barcode data": the cab answers with status error ``B`` and
drops the WHOLE job — on a 6-across row that is six labels, and the printer is
shared with skladVA, which then also sees an error state. Rendering is where
the mistake can still be reported as a 400, so the capacity check lives here.

Capacity model
--------------
:func:`codewords_needed` is a CONSERVATIVE estimate: the smaller of plain
ASCII encodation (a digit pair is one codeword, any other ASCII byte one,
anything above 127 two) and C40 (one latch codeword, two codewords per three
characters, one unlatch codeword). A real encoder can occasionally do better
— it may skip the unlatch when the symbol is exactly full — so a borderline
payload can be refused here that the printer would have accepted. That is the
safe direction to be wrong in. Crockford codes (8 characters, digits plus
upper-case letters) need 6–8 codewords, so 12x12 (5) never fits one and 14x14
(8) always does.
"""

from __future__ import annotations

from typing import Any

# ECC 200 symbol sizes (rows, cols) -> data codewords, ISO/IEC 16022 table 7.
# Square sizes up to 26x26 and the six rectangular sizes; anything larger is
# far beyond what a short code needs and would not fit a small label anyway.
DATA_CODEWORDS: dict[tuple[int, int], int] = {
    (10, 10): 3,
    (12, 12): 5,
    (14, 14): 8,
    (16, 16): 12,
    (18, 18): 18,
    (20, 20): 22,
    (22, 22): 30,
    (24, 24): 36,
    (26, 26): 44,
    (8, 18): 5,
    (8, 32): 10,
    (12, 26): 16,
    (12, 36): 22,
    (16, 36): 32,
    (16, 48): 49,
}

# Characters C40 encodes in a single value (the "basic set").
_C40_BASIC = frozenset(" 0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ")


class DataMatrixSizeError(ValueError):
    """A fixed symbol size is unknown or too small for its payload."""


def _ascii_codewords(payload: str) -> int:
    count = 0
    i = 0
    while i < len(payload):
        ch = payload[i]
        if ch.isdigit() and i + 1 < len(payload) and payload[i + 1].isdigit():
            count += 1
            i += 2
            continue
        count += 2 if ord(ch) > 127 else 1
        i += 1
    return count


def _c40_codewords(payload: str) -> int | None:
    """C40 cost, or None when a character falls outside the basic set."""
    if not payload or any(ch not in _C40_BASIC for ch in payload):
        return None
    triples = -(-len(payload) // 3)  # ceil
    return 1 + 2 * triples + 1  # latch + data + unlatch


def codewords_needed(payload: str) -> int:
    """Conservative data-codeword count for ``payload`` (see module docstring)."""
    ascii_cost = _ascii_codewords(payload)
    c40_cost = _c40_codewords(payload)
    return ascii_cost if c40_cost is None else min(ascii_cost, c40_cost)


def fits(payload: str, rows: int, cols: int) -> bool:
    """True when the ``rows`` x ``cols`` symbol can hold ``payload``.

    Raises :class:`DataMatrixSizeError` for a size ECC 200 does not define.
    """
    capacity = DATA_CODEWORDS.get((rows, cols))
    if capacity is None:
        raise DataMatrixSizeError(f"{rows}x{cols} is not a DataMatrix ECC 200 size")
    return codewords_needed(payload) <= capacity


def fixed_size(element: dict[str, Any]) -> tuple[int, int] | None:
    """The element's ``(rows, cols)`` when it pins a symbol size, else None.

    Both or neither: a lone ``rows`` is rejected, because the cab would then
    pick the other dimension itself and the symbol's footprint on the label
    would depend on the payload.
    """
    rows = element.get("rows")
    cols = element.get("cols")
    if rows is None and cols is None:
        return None
    try:
        size = (int(rows), int(cols))  # type: ignore[arg-type]
    except (TypeError, ValueError) as exc:
        raise DataMatrixSizeError("datamatrix rows and cols must both be set") from exc
    if size not in DATA_CODEWORDS:
        raise DataMatrixSizeError(f"{size[0]}x{size[1]} is not a DataMatrix ECC 200 size")
    return size


def options(element: dict[str, Any], payload: str) -> str:
    """The ``+options`` suffix for a DataMatrix ``B`` command.

    ``+ROWSx+COLSx`` when the element pins a size (after the capacity check),
    ``+RECT`` when it only asks for "rectangular, printer's choice", else
    nothing (square, printer's choice).
    """
    size = fixed_size(element)
    if size is not None:
        rows, cols = size
        if not fits(payload, rows, cols):
            raise DataMatrixSizeError(
                f"a {rows}x{cols} DataMatrix holds {DATA_CODEWORDS[size]} codewords; "
                f"{len(payload)} characters need {codewords_needed(payload)}"
            )
        return f"+ROWS{rows}+COLS{cols}"
    if element.get("rect"):
        return "+RECT"
    return ""


__all__ = [
    "DATA_CODEWORDS",
    "DataMatrixSizeError",
    "codewords_needed",
    "fits",
    "fixed_size",
    "options",
]
