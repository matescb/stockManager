"""Multi-across rows, the DataMatrix element, media keys, the sample row.

Pure-function tests: no DB, no HTTP, no printer. The golden JScript below is
the exact byte stream a 6-across 10x5 mm row sends to the cab — if a refactor
changes it, the physical labels move.
"""

from __future__ import annotations

from typing import Any

import pytest

from app.domain.printing import datamatrix, label_render, media, sample_sheet
from app.domain.printing.default_templates import BAG_STICKER, BOARD_LABEL


class _Template:
    """Duck-typed template: geometry attrs + `elements` (see test_label_render)."""

    def __init__(self, elements: list[dict[str, Any]], **geometry: Any) -> None:
        self.width_mm = geometry.get("width_mm", 10.0)
        self.height_mm = geometry.get("height_mm", 5.0)
        self.gap_mm = geometry.get("gap_mm", 2.0)
        self.heat = geometry.get("heat", 100)
        self.speed = geometry.get("speed", 0)
        self.method = geometry.get("method", "T")
        self.columns = geometry.get("columns", 1)
        self.column_pitch_mm = geometry.get("column_pitch_mm")
        self.edge_margin_mm = geometry.get("edge_margin_mm", 0.0)
        self.elements = elements


def _from_spec(spec: dict[str, Any]) -> _Template:
    geometry = {k: v for k, v in spec.items() if k not in ("elements", "name", "dpi")}
    return _Template(list(spec["elements"]), **geometry)


def _ctx(code: str) -> dict[str, str]:
    return {
        "code": code,
        "code_head": code[:4],
        "code_tail": code[4:],
        "url": f"https://example.test/c/{code}",
    }


def _lines(jscript: str) -> list[str]:
    return [line for line in jscript.split("\r\n") if line]


_CODES = ["AB3Q7K2M", "CD4R8M3N", "EF5S9N4P", "GH6T0P5Q", "JK7V1Q6R", "MN8W2R7S", "PQ9X3S8T"]


# ---------------------------------------------------------------------------
# Rows — golden JScript
# ---------------------------------------------------------------------------


def test_board_label_row_matches_the_golden_jscript():
    """Six labels in one wide `S`: the row is 1 + 5*12 + 10 = 71 mm across and
    each column's elements are shifted by edge margin + i * pitch."""
    rows = label_render.render_rows(_from_spec(BOARD_LABEL), [_ctx(c) for c in _CODES[:6]])
    assert len(rows) == 1
    expected = [
        "m m",
        "J",
        "H 100,0,T",
        "S l1;0,0,5,7,71",
    ]
    for index, code in enumerate(_CODES[:6]):
        dx = 1 + index * 12
        expected += [
            f"B {0.5 + dx:g},0.7,0,DATAMATRIX+ROWS14+COLS14,0.254;{code}",
            f"T {4.6 + dx:g},2.01111,0,3,pt5;{code[:4]}",
            f"T {4.6 + dx:g},4.01111,0,3,pt5;{code[4:]}",
        ]
    expected.append("A 1")
    assert rows[0] == "\r\n".join(expected) + "\r\n"


def test_last_row_may_be_partial_but_keeps_the_full_roll_width():
    rows = label_render.render_rows(_from_spec(BOARD_LABEL), [_ctx(c) for c in _CODES])
    assert len(rows) == 2
    second = _lines(rows[1])
    # Same S geometry as a full row — it describes the roll, not the content.
    assert second[3] == "S l1;0,0,5,7,71"
    symbols = [ln for ln in second if ln.startswith("B ")]
    assert symbols == ["B 1.5,0.7,0,DATAMATRIX+ROWS14+COLS14,0.254;PQ9X3S8T"]


def test_render_rows_of_nothing_is_no_rows():
    assert label_render.render_rows(_from_spec(BOARD_LABEL), []) == []


def test_single_column_rows_are_one_label_each_and_match_render():
    template = _Template([{"kind": "text", "binding": "code"}], width_mm=50, height_mm=30)
    rows = label_render.render_rows(template, [_ctx(c) for c in _CODES[:3]])
    assert len(rows) == 3
    assert rows[0] == label_render.render(template, _ctx(_CODES[0]))
    assert _lines(rows[0])[3] == "S l1;0,0,30,32,50"


def test_null_pitch_means_labels_butt_together():
    template = _Template([{"kind": "text", "x_mm": 1, "binding": "code"}], columns=3)
    row = label_render.render_rows(template, [_ctx(c) for c in _CODES[:3]])[0]
    lines = _lines(row)
    assert lines[3] == "S l1;0,0,5,7,30"
    assert [ln.split(",")[0] for ln in lines if ln.startswith("T ")] == ["T 1", "T 11", "T 21"]


@pytest.mark.parametrize("columns", [0, label_render.MAX_COLUMNS + 1])
def test_out_of_range_columns_are_refused(columns: int):
    with pytest.raises(label_render.LabelRenderError):
        label_render.render_rows(_Template([], columns=columns), [_ctx("AB3Q7K2M")])


def test_a_row_cannot_hold_more_cells_than_columns():
    template = _Template([], columns=2)
    cells = [(_ctx(c), None) for c in _CODES[:3]]
    with pytest.raises(label_render.LabelRenderError):
        label_render.render_cells(template, cells)


def test_render_cells_never_mutates_the_template_elements():
    elements = [{"kind": "text", "x_mm": 1.0, "binding": "code"}]
    template = _Template(elements, columns=3, column_pitch_mm=12)
    label_render.render_rows(template, [_ctx(c) for c in _CODES[:3]])
    assert elements == [{"kind": "text", "x_mm": 1.0, "binding": "code"}]


# ---------------------------------------------------------------------------
# Sanitize runs on every fragment of every cell
# ---------------------------------------------------------------------------


def test_every_cell_of_a_row_is_sanitised():
    """A hostile value in ANY column must not open a new JScript command."""
    hostile = "X\r\nA 500\r\nT 0,0,0,3,pt9;PWNED;"
    template = _Template(
        [
            {"kind": "datamatrix", "text": "{{code}}"},
            {"kind": "qr", "binding": "code"},
            {"kind": "barcode1d", "binding": "code"},
            {"kind": "text", "binding": "code"},
            {"kind": "text", "binding": "code_tail", "font": "Evil;Font\r\nA 9"},
        ],
        columns=6,
        column_pitch_mm=12,
    )
    contexts = [
        {"code": f"{hostile}{i}", "code_tail": hostile, "url": hostile} for i in range(6)
    ]
    row = label_render.render_rows(template, contexts)[0]
    lines = row.split("\r\n")
    assert [ln for ln in lines if ln.startswith("A ")] == ["A 1"]
    assert not any(ln.startswith("T 0,0,0,3,pt9") for ln in lines)
    for line in lines:
        if line.startswith(("B ", "T ", "F ")):
            # Exactly one field terminator: the one the command itself owns.
            assert line.count(";") == 1, line


# ---------------------------------------------------------------------------
# The datamatrix element
# ---------------------------------------------------------------------------


def test_datamatrix_defaults_to_the_bare_code_not_the_url():
    out = label_render.render(_Template([{"kind": "datamatrix"}]), _ctx("AB3Q7K2M"))
    symbol = [ln for ln in _lines(out) if ln.startswith("B ")][0]
    assert symbol == "B 0,0,0,DATAMATRIX,0.254;AB3Q7K2M"


def test_datamatrix_rect_option():
    out = label_render.render(
        _Template([{"kind": "datamatrix", "rect": True, "dotsize_mm": 0.3}]), _ctx("AB3Q7K2M")
    )
    assert "B 0,0,0,DATAMATRIX+RECT,0.3;AB3Q7K2M" in _lines(out)


def test_datamatrix_too_small_for_the_code_is_a_render_error():
    """12x12 holds 5 codewords; an 8-char Crockford code needs 8. The printer
    would reject the whole row (status B), so the renderer refuses first."""
    template = _Template([{"kind": "datamatrix", "rows": 12, "cols": 12}])
    with pytest.raises(label_render.LabelRenderError, match="12x12"):
        label_render.render(template, _ctx("AB3Q7K2M"))


@pytest.mark.parametrize("size", [{"rows": 13, "cols": 13}, {"rows": 14}])
def test_datamatrix_unknown_or_half_pinned_size_is_a_render_error(size: dict[str, int]):
    with pytest.raises(label_render.LabelRenderError):
        label_render.render(_Template([{"kind": "datamatrix", **size}]), _ctx("AB3Q7K2M"))


def test_empty_datamatrix_payload_emits_no_command():
    out = label_render.render(_Template([{"kind": "datamatrix"}]), {"code": ""})
    assert not any(ln.startswith("B ") for ln in _lines(out))


@pytest.mark.parametrize(
    ("payload", "rows", "cols", "expected"),
    [
        ("AB3Q7K2M", 12, 12, False),
        ("AB3Q7K2M", 14, 14, True),
        ("AB3Q7K2M", 8, 32, True),
        ("ZZZZZZZZ", 14, 14, True),
        ("12345678", 12, 12, True),  # digit pairs: 4 codewords
        ("12345678901", 12, 12, False),
    ],
)
def test_datamatrix_capacity(payload: str, rows: int, cols: int, expected: bool):
    assert datamatrix.fits(payload, rows, cols) is expected


# ---------------------------------------------------------------------------
# Built-in roll templates
# ---------------------------------------------------------------------------


def test_bag_sticker_is_a_single_qr_of_the_url_plus_the_code():
    out = label_render.render(_from_spec(BAG_STICKER), _ctx("AB3Q7K2M"))
    lines = _lines(out)
    assert lines[3] == "S l1;0,0,25,27,25"
    assert any(
        ln.startswith("B 4,1.5,0,QRCODE") and ln.endswith(";https://example.test/c/AB3Q7K2M")
        for ln in lines
    )
    assert any(ln.startswith("T ") and ln.endswith(";AB3Q7K2M") for ln in lines)


def test_board_label_media_key_is_10x5x6():
    assert media.template_media_key(_from_spec(BOARD_LABEL)) == "10x5x6"
    assert media.template_media_key(_from_spec(BAG_STICKER)) == "25x25x1"


# ---------------------------------------------------------------------------
# Media keys + guard (pure half)
# ---------------------------------------------------------------------------


def test_media_key_is_canonical():
    assert media.media_key(10, 5, 6) == "10x5x6"
    assert media.media_key("10.00", "5.0", 6) == "10x5x6"
    assert media.media_key(25.004, 25, None) == "25x25x1"
    assert media.parse_media_key("10x5x6") == (10.0, 5.0, 6)


@pytest.mark.parametrize(
    ("loaded", "job", "expected"),
    [
        (None, "10x5x6", None),  # no setting: behave as today
        ("10x5x6", None, None),  # legacy job with no media: never held
        ("10x5x6", "10x5x6", None),
        ("25x25x1", "10x5x6", "waiting for media 10x5x6"),
    ],
)
def test_held_reason(loaded: str | None, job: str | None, expected: str | None):
    assert media.held_reason(loaded, job) == expected


# ---------------------------------------------------------------------------
# DataMatrix sample row
# ---------------------------------------------------------------------------


def test_sample_row_has_one_variant_per_column_with_captions():
    template = _from_spec(BOARD_LABEL)
    cells = sample_sheet.sample_cells(template, _ctx("AB3Q7K2M"))
    assert len(cells) == 6
    row = label_render.render_cells(template, cells)
    lines = _lines(row)
    symbols = [ln for ln in lines if ln.startswith("B ")]
    # 12x12 cannot hold the code: it is a caption, not a symbol.
    assert len(symbols) == 5
    assert all(ln.endswith(";AB3Q7K2M") for ln in symbols)
    assert symbols[0] == "B 1.5,0.7,0,DATAMATRIX,0.254;AB3Q7K2M"  # auto, column 1
    assert "B 25.5,0.7,0,DATAMATRIX+ROWS14+COLS14,0.254;AB3Q7K2M" in symbols
    assert "B 37.5,0.7,0,DATAMATRIX+ROWS16+COLS16,0.254;AB3Q7K2M" in symbols
    assert "B 49.5,0.4,0,DATAMATRIX+ROWS8+COLS32,0.254;AB3Q7K2M" in symbols
    assert "B 61.5,0.7,0,DATAMATRIX+ROWS14+COLS14,0.296;AB3Q7K2M" in symbols
    captions = [ln.split(";", 1)[1] for ln in lines if ln.startswith("T ")]
    assert captions == ["auto", "12x12 n/a", "14x14", "16x16", "8x32", "14x14L"]
