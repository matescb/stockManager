"""The built-in default label layout for each codeable entity type.

Adapted from the sibling skladVA project's seeding script (/mnt/data/WORK/sklad,
``backend/scripts/seed_label_templates.py``). skladVA is single-tenant, so a
one-shot script writing global rows was enough. Here templates are
workspace-scoped, so the catalog lives in Python as the single source of truth
and ``template_service.ensure_defaults`` materialises it into a workspace
on demand (idempotently) — the same lazy-materialisation shape #892 chose for
object codes, for the same reason: most of these rows are only wanted by the
workspaces that actually print.

Deliberately NOT a migration data-backfill: the catalog would then exist twice
(here and frozen in SQL) and drift on the first tweak, and a workspace created
after the migration would get nothing.

Layout
------
Every default is the same shape, sized to the stock: a QR carrying ``{{url}}``
(the scan-to-open link) on the left, the human-readable ``{{code}}`` beneath it
so a smudged label can still be typed back in, and the object's name — plus one
type-specific line — to its right. Numbers are millimetres from the label's
top-left corner.
"""

from __future__ import annotations

from typing import Any, TypedDict


class DefaultTemplateSpec(TypedDict):
    """One built-in template: the row fields ``ensure_defaults`` inserts."""

    name: str
    width_mm: float
    height_mm: float
    gap_mm: float
    heat: int
    speed: int
    method: str
    dpi: int
    columns: int
    column_pitch_mm: float | None
    edge_margin_mm: float
    elements: list[dict[str, Any]]


# Standard stock for these defaults: 50 x 30 mm die-cut with a 3 mm gap, the
# common small-parts label. An operator on different stock edits the geometry
# (or creates their own template); nothing downstream assumes these numbers.
_W = 50.0
_H = 30.0
_GAP = 3.0

# Shared geometry of the QR block: a 20 mm square symbol in the left column
# with the code typeset directly under it.
_QR_X = 2.0
_QR_Y = 2.0
_QR_DOTSIZE = 0.5
_CODE_Y = 23.0
_TEXT_X = 25.0


def _qr() -> dict[str, Any]:
    """The scan target. No explicit binding: ``qr`` defaults to ``{{url}}``."""
    return {
        "kind": "qr",
        "x_mm": _QR_X,
        "y_mm": _QR_Y,
        "dotsize_mm": _QR_DOTSIZE,
        "ec": "M",
    }


def _code_caption() -> dict[str, Any]:
    """The human-transcribable fallback for when the QR will not scan."""
    return {
        "kind": "text",
        "x_mm": _QR_X,
        "y_mm": _CODE_Y,
        "binding": "code",
        "font": 5,  # Swiss 721 Bold — this is the line people read aloud.
        "size_pt": 9,
    }


def _line(y_mm: float, binding: str, *, size_pt: int = 8, font: int = 3) -> dict[str, Any]:
    return {
        "kind": "text",
        "x_mm": _TEXT_X,
        "y_mm": y_mm,
        "binding": binding,
        "font": font,
        "size_pt": size_pt,
    }


def _spec(name: str, extra_lines: list[dict[str, Any]]) -> DefaultTemplateSpec:
    return DefaultTemplateSpec(
        name=name,
        width_mm=_W,
        height_mm=_H,
        gap_mm=_GAP,
        heat=100,
        speed=0,
        method="T",
        dpi=300,
        columns=1,
        column_pitch_mm=None,
        edge_margin_mm=0.0,
        elements=[
            _qr(),
            _code_caption(),
            _line(3.0, "name", size_pt=9, font=5),
            *extra_lines,
        ],
    )


# One built-in per codeable entity type. Keys MUST stay in step with
# ``models.LABEL_ENTITY_TYPES`` — `test_label_templates.py` pins that.
BUILT_IN_TEMPLATES: dict[str, DefaultTemplateSpec] = {
    "part": _spec(
        "Part label (default)",
        [_line(10.0, "mpn"), _line(15.0, "manufacturer")],
    ),
    "lot": _spec(
        "Lot label (default)",
        [_line(10.0, "part_name"), _line(15.0, "serial")],
    ),
    "storage_location": _spec(
        "Storage location label (default)",
        [_line(10.0, "description")],
    ),
    "order": _spec(
        "Order label (default)",
        [_line(10.0, "supplier"), _line(15.0, "status")],
    ),
    "build": _spec(
        "Build label (default)",
        [_line(10.0, "project_name"), _line(15.0, "quantity")],
    ),
    # A unit's serial is its code (ADR-0038). Boards carry the pre-printed
    # 10x5 mm "Board label 10x5, 6 across" (a named unit template below);
    # this 50x30 default is for a device box or a unit with a minted code.
    "unit": _spec(
        "Unit label (default)",
        [_line(10.0, "part_name"), _line(15.0, "status")],
    ),
}


# ---------------------------------------------------------------------------
# Named extras — the owner's two physical rolls
# ---------------------------------------------------------------------------
#
# Not defaults: the per-type defaults above stay the 50x30 layouts, and these
# are materialised NEXT to them (non-default, matched by name) so seeding never
# re-points what an existing print flow picks. Geometry that depends on the
# physical roll — gap, column pitch, edge margin — is a best guess the owner
# corrects after measuring a roll; nothing downstream assumes these numbers.

BAG_STICKER_NAME = "Bag sticker 25x25"
BOARD_LABEL_NAME = "Board label 10x5, 6 across"

# 600 dpi: one dot is 0.0423 mm, so module sizes are whole-dot multiples.
_BAG_QR_DOTSIZE = 0.508  # 12 dots; a version-3 QR (29 modules) is 14.7 mm
_BOARD_DM_DOTSIZE = 0.254  # 6 dots; a 14x14 DataMatrix is 3.6 mm

BAG_STICKER: DefaultTemplateSpec = DefaultTemplateSpec(
    name=BAG_STICKER_NAME,
    width_mm=25.0,
    height_mm=25.0,
    gap_mm=2.0,
    heat=100,
    speed=0,
    method="T",
    dpi=600,
    columns=1,
    column_pitch_mm=None,
    edge_margin_mm=0.0,
    elements=[
        # Scan-to-open for the phone camera: the full /c/{code} URL.
        {"kind": "qr", "x_mm": 4.0, "y_mm": 1.5, "dotsize_mm": _BAG_QR_DOTSIZE, "ec": "M"},
        {"kind": "text", "x_mm": 4.0, "y_mm": 20.0, "binding": "code", "font": 5, "size_pt": 9},
    ],
)

BOARD_LABEL: DefaultTemplateSpec = DefaultTemplateSpec(
    name=BOARD_LABEL_NAME,
    width_mm=10.0,
    height_mm=5.0,
    gap_mm=2.0,
    heat=100,
    speed=0,
    method="T",
    dpi=600,
    columns=6,
    column_pitch_mm=12.0,  # 10 mm label + 2 mm between columns
    edge_margin_mm=1.0,
    elements=[
        # The BARE code, for a keyboard-wedge hand scanner: it types the
        # payload into the focused field, so a URL would be noise. Fixed
        # 14x14 so the symbol is the same 3.6 mm on every label; 0.5 mm left /
        # 0.7 mm top leave a quiet zone of at least one module.
        {
            "kind": "datamatrix",
            "x_mm": 0.5,
            "y_mm": 0.7,
            "dotsize_mm": _BOARD_DM_DOTSIZE,
            "rows": 14,
            "cols": 14,
        },
        # Eight characters do not fit one line in the 5.5 mm beside the
        # symbol, so the code is printed as two groups of four.
        {"kind": "text", "x_mm": 4.6, "y_mm": 0.6, "binding": "code_head", "font": 3, "size_pt": 5},
        {"kind": "text", "x_mm": 4.6, "y_mm": 2.6, "binding": "code_tail", "font": 3, "size_pt": 5},
    ],
)

# (entity_type, spec). A bag sticker identifies ONE bag — a lot; a board label
# identifies one board — a unit (ADR-0038), so it is offered when printing a
# unit's label.
NAMED_TEMPLATES: tuple[tuple[str, DefaultTemplateSpec], ...] = (
    ("lot", BAG_STICKER),
    ("unit", BOARD_LABEL),
)


__all__ = [
    "BAG_STICKER",
    "BAG_STICKER_NAME",
    "BOARD_LABEL",
    "BOARD_LABEL_NAME",
    "BUILT_IN_TEMPLATES",
    "DefaultTemplateSpec",
    "NAMED_TEMPLATES",
]
