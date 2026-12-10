"""The DataMatrix readability sample row — pure cell builder.

Before the board-label format is fixed, the owner prints ONE row of the
10x5 mm six-across roll in which every label carries the SAME code in a
different DataMatrix variant, then tries each with the USB hand scanner and
the phone camera. This module builds that row's cells; queueing it is
``label_batch.queue_datamatrix_sample``.

Variants, left to right (one per column; a template with fewer columns
gets more rows):

=========  =============================================================
``auto``   square, the printer picks the size (14x14 for an 8-char code)
``12x12``  the smallest square that was asked about — an 8-character
           Crockford code needs 6–8 codewords and 12x12 holds 5, so this
           cell prints the caption ``12x12 n/a`` and no symbol. Printing it
           anyway would make the cab reject the whole row (status ``B``).
``14x14``  the board-label default, 6-dot modules (3.6 mm)
``16x16``  one size up, same module (4.1 mm)
``8x32``   rectangular, 2.0 x 8.1 mm — caption goes underneath
``14x14L`` the default size with 7-dot modules (4.1 mm): bigger modules,
           same symbol, to separate "too small" from "too dense"
=========  =============================================================

Each cell is captioned with its variant name, so the printed row is
self-describing. Pure: no DB, no settings.
"""

from __future__ import annotations

from typing import Any, NamedTuple

from app.domain.printing import datamatrix
from app.domain.printing.label_render import Cell


class Variant(NamedTuple):
    name: str
    rows: int | None
    cols: int | None
    dotsize_mm: float | None  # None = the template's module size


_LARGE_MODULE_MM = 0.296  # 7 dots at 600 dpi

VARIANTS: tuple[Variant, ...] = (
    Variant("auto", None, None, None),
    Variant("12x12", 12, 12, None),
    Variant("14x14", 14, 14, None),
    Variant("16x16", 16, 16, None),
    Variant("8x32", 8, 32, None),
    Variant("14x14L", 14, 14, _LARGE_MODULE_MM),
)

# Fallbacks when the template carries no datamatrix element to copy from.
_DEFAULT_X_MM = 0.5
_DEFAULT_Y_MM = 0.7
_DEFAULT_DOTSIZE_MM = 0.254
_AUTO_ASSUMED_MODULES = 14  # what the printer picks for an 8-char code
_CAPTION_GAP_MM = 0.4
_CAPTION_SIZE_PT = 5
_RECT_Y_MM = 0.4  # a rectangle sits higher so its caption fits underneath


def _base_symbol(template: Any) -> dict[str, Any]:
    for element in getattr(template, "elements", None) or []:
        if isinstance(element, dict) and element.get("kind") == "datamatrix":
            return element
    return {}


def _caption(x_mm: float, y_mm: float, text: str) -> dict[str, Any]:
    return {
        "kind": "text",
        "x_mm": round(x_mm, 2),
        "y_mm": round(y_mm, 2),
        "text": text,
        "font": 3,
        "size_pt": _CAPTION_SIZE_PT,
    }


def _variant_elements(variant: Variant, base: dict[str, Any], code: str) -> list[dict[str, Any]]:
    x = float(base.get("x_mm", _DEFAULT_X_MM))
    y = float(base.get("y_mm", _DEFAULT_Y_MM))
    dotsize = variant.dotsize_mm or float(base.get("dotsize_mm", _DEFAULT_DOTSIZE_MM))

    if variant.rows is not None and variant.cols is not None:
        if not datamatrix.fits(code, variant.rows, variant.cols):
            return [_caption(x, y, f"{variant.name} n/a")]

    rows = variant.rows or _AUTO_ASSUMED_MODULES
    cols = variant.cols or _AUTO_ASSUMED_MODULES
    rectangular = cols > rows
    if rectangular:
        y = _RECT_Y_MM
    symbol: dict[str, Any] = {
        "kind": "datamatrix",
        "x_mm": x,
        "y_mm": y,
        "dotsize_mm": dotsize,
        "text": "{{code}}",
    }
    if variant.rows is not None:
        symbol["rows"] = variant.rows
        symbol["cols"] = variant.cols
    if rectangular:
        caption = _caption(x, y + rows * dotsize + _CAPTION_GAP_MM, variant.name)
    else:
        caption = _caption(x + cols * dotsize + _CAPTION_GAP_MM, y, variant.name)
    return [symbol, caption]


def sample_cells(template: Any, context: dict[str, str]) -> list[Cell]:
    """One cell per variant, all carrying ``context["code"]``.

    Position and module size come from the template's own datamatrix element
    (so a re-measured template is what gets tested); the variant overrides
    size and, for ``14x14L``, module size.
    """
    base = _base_symbol(template)
    code = context.get("code", "")
    return [(context, _variant_elements(variant, base, code)) for variant in VARIANTS]


__all__ = ["VARIANTS", "Variant", "sample_cells"]
