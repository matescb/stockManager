"""`geometry_signature` — the land-pattern / pin-list identity used by the
`footprint-dedupe` job and the upload-time duplicate check (plan items 10
and 12)."""
from __future__ import annotations

import pytest

from app.domain.eda import geometry_signature as gs


def _pad(number, x, y, w=0.6, h=0.5, *, kind="smd", shape="roundrect", angle=None, extra=""):
    at = f"(at {x} {y}{'' if angle is None else f' {angle}'})"
    layers = '(layers "F.Cu" "F.Paste" "F.Mask")' if kind == "smd" else '(layers "*.Cu" "*.Mask")'
    return f'(pad "{number}" {kind} {shape} {at} (size {w} {h}) {layers} {extra})'


def _fp(name, pads, models=()):
    body = " ".join(pads)
    model = " ".join(f'(model "{m}" (offset (xyz 0 0 0)))' for m in models)
    head = f'(footprint "{name}" (layer "F.Cu") (fp_text reference "REF**" (at 0 0))'
    return f"{head} {body} {model})"


TWO_PAD = [_pad("1", -0.5, 0), _pad("2", 0.5, 0)]


def test_names_text_and_pad_order_do_not_change_the_signature() -> None:
    a = gs.footprint_signature_text(_fp("0402", TWO_PAD))
    b = gs.footprint_signature_text(_fp("C_0402_1005Metric", list(reversed(TWO_PAD))))
    assert a.digest == b.digest
    assert a.pad_count == 2


def test_rounding_is_to_a_hundredth_of_a_millimetre() -> None:
    a = gs.footprint_signature_text(_fp("a", [_pad("1", -0.5, 0), _pad("2", 0.5, 0)]))
    b = gs.footprint_signature_text(_fp("b", [_pad("1", -0.501, 0), _pad("2", 0.501, 0)]))
    c = gs.footprint_signature_text(_fp("c", [_pad("1", -0.52, 0), _pad("2", 0.52, 0)]))
    assert a.digest == b.digest
    assert a.digest != c.digest


@pytest.mark.parametrize("field", ["size", "shape", "drill", "layers", "number", "kind"])
def test_every_pad_attribute_takes_part(field) -> None:
    base = gs.footprint_signature_text(_fp("a", TWO_PAD))
    changed = {
        "size": [_pad("1", -0.5, 0, w=0.7), _pad("2", 0.5, 0, w=0.7)],
        "shape": [_pad("1", -0.5, 0, shape="rect"), _pad("2", 0.5, 0, shape="rect")],
        "drill": [
            _pad("1", -0.5, 0, kind="thru_hole", shape="circle", extra="(drill 0.3)"),
            _pad("2", 0.5, 0, kind="thru_hole", shape="circle", extra="(drill 0.3)"),
        ],
        "layers": [
            '(pad "1" smd roundrect (at -0.5 0) (size 0.6 0.5) (layers "B.Cu" "B.Paste" "B.Mask"))',
            '(pad "2" smd roundrect (at 0.5 0) (size 0.6 0.5) (layers "B.Cu" "B.Paste" "B.Mask"))',
        ],
        "number": [_pad("A", -0.5, 0), _pad("K", 0.5, 0)],
        "kind": [_pad("1", -0.5, 0), _pad("2", 0.5, 0), _pad("3", 0, 1)],
    }[field]
    assert gs.footprint_signature_text(_fp("b", changed)).digest != base.digest


def test_drill_size_takes_part() -> None:
    def tht(drill):
        extra = f"(drill {drill})"
        return gs.footprint_signature_text(_fp("t", [
            _pad("1", -1.27, 0, 1.6, 1.6, kind="thru_hole", shape="circle", extra=extra),
            _pad("2", 1.27, 0, 1.6, 1.6, kind="thru_hole", shape="circle", extra=extra),
        ])).digest
    assert tht(0.8) != tht(1.0)


def test_a_pad_drawn_quarter_turned_is_the_same_copper() -> None:
    # A rect at 90 degrees IS a rect with w and h swapped, in the same place.
    a = _fp("a", [
        _pad("1", -0.5, 0, 0.6, 0.5, shape="rect"),
        _pad("2", 0.5, 0, 0.6, 0.5, shape="rect"),
    ])
    b = _fp("b", [
        _pad("1", -0.5, 0, 0.5, 0.6, shape="rect", angle=90),
        _pad("2", 0.5, 0, 0.5, 0.6, shape="rect", angle=90),
    ])
    assert gs.footprint_signature_text(a).digest == gs.footprint_signature_text(b).digest


@pytest.mark.parametrize(
    "other",
    [
        # Origin on pad 1 instead of centred: "update footprints from
        # library" keeps the anchor, so the copper would move 0.5 mm.
        [_pad("1", 0, 0), _pad("2", 1.0, 0)],
        # The same pattern drawn rotated 90 / 180 degrees: on a board the
        # copper would turn, and the pick-and-place rotation change.
        [_pad("1", 0, 0.5, angle=90), _pad("2", 0, -0.5, angle=90)],
        [_pad("1", 0.5, 0, angle=180), _pad("2", -0.5, 0, angle=180)],
        # Mirrored: pad 1 on the other side swaps the nets of every board.
        [_pad("1", 0.5, 0), _pad("2", -0.5, 0)],
    ],
    ids=["origin_on_pin_1", "rotated_90", "rotated_180", "mirrored"],
)
def test_the_footprint_frame_is_part_of_the_identity(other) -> None:
    a = _fp("a", [_pad("1", -0.5, 0), _pad("2", 0.5, 0)])
    assert gs.footprint_signature_text(a).digest != gs.footprint_signature_text(
        _fp("b", other)
    ).digest


SOIC = [(-2.7, -1.905), (-2.7, -0.635), (-2.7, 0.635), (-2.7, 1.905),
        (2.7, 1.905), (2.7, 0.635), (2.7, -0.635), (2.7, -1.905)]


def test_a_mirrored_chiral_pattern_is_not_the_same_footprint() -> None:
    a = _fp("a", [_pad(str(i + 1), x, y, 1.5, 0.6) for i, (x, y) in enumerate(SOIC)])
    b = _fp("b", [_pad(str(i + 1), x, -y, 1.5, 0.6) for i, (x, y) in enumerate(SOIC)])
    assert gs.footprint_signature_text(a).digest != gs.footprint_signature_text(b).digest


@pytest.mark.parametrize(
    "extra",
    [
        "(chamfer_ratio 0.25) (chamfer top_left)",
        "(rect_delta 0 0.2)",
    ],
    ids=["chamfer", "trapezoid"],
)
def test_pad_corner_and_trapezoid_shapes_take_part(extra) -> None:
    plain = _fp("a", [_pad("1", -0.5, 0, shape="rect"), _pad("2", 0.5, 0, shape="rect")])
    shaped = _fp("b", [
        _pad("1", -0.5, 0, shape="rect", extra=extra),
        _pad("2", 0.5, 0, shape="rect"),
    ])
    assert gs.footprint_signature_text(plain).digest != gs.footprint_signature_text(shaped).digest


@pytest.mark.parametrize(
    "item",
    [
        # A net-tie bridge / thermal spreader drawn as copper.
        '(fp_poly (pts (xy -0.3 -0.1) (xy 0.3 -0.1) (xy 0.3 0.1) (xy -0.3 0.1)) '
        '(stroke (width 0) (type solid)) (fill solid) (layer "F.Cu") (uuid "u1"))',
        '(fp_line (start -0.5 0) (end 0.5 0) (stroke (width 0.2) (type solid)) '
        '(layer "B.Cu"))',
        '(zone (net 0) (net_name "") (layers "F.Cu") (hatch edge 0.5) '
        '(polygon (pts (xy -1 -1) (xy 1 -1) (xy 1 1) (xy -1 1))))',
    ],
    ids=["fp_poly_on_F.Cu", "fp_line_on_B.Cu", "zone"],
)
def test_non_pad_copper_takes_part(item) -> None:
    a = _fp("a", TWO_PAD)
    b = _fp("b", [*TWO_PAD, item])
    assert gs.footprint_signature_text(a).digest != gs.footprint_signature_text(b).digest


def test_silkscreen_and_ids_do_not_take_part() -> None:
    a = _fp("a", TWO_PAD)
    b = _fp("b", [
        *TWO_PAD,
        '(fp_line (start -1 -1) (end 1 -1) (stroke (width 0.12) (type solid)) '
        '(layer "F.SilkS") (uuid "x"))',
    ])
    c_item = (
        '(fp_poly (pts (xy -0.3 -0.1) (xy 0.3 -0.1) (xy 0.3 0.1)) (layer "F.Cu") (uuid "{}"))'
    )
    assert gs.footprint_signature_text(a).digest == gs.footprint_signature_text(b).digest
    assert (
        gs.footprint_signature_text(_fp("c", [*TWO_PAD, c_item.format("1")])).digest
        == gs.footprint_signature_text(_fp("d", [*TWO_PAD, c_item.format("2")])).digest
    )


def test_model_refs_come_from_the_model_nodes_by_stem() -> None:
    node_text = _fp(
        "a",
        TWO_PAD,
        models=(
            "${KICAD9_3DMODEL_DIR}/Capacitor_SMD.3dshapes/C_0402_1005Metric.wrl",
            "${KICAD9_3DMODEL_DIR}/Capacitor_SMD.3dshapes/C_0402_1005Metric.step",
        ),
    )
    sig = gs.footprint_signature_text(node_text)
    assert sig.model_paths == (
        "${KICAD9_3DMODEL_DIR}/Capacitor_SMD.3dshapes/C_0402_1005Metric.wrl",
        "${KICAD9_3DMODEL_DIR}/Capacitor_SMD.3dshapes/C_0402_1005Metric.step",
    )
    assert gs.external_model_refs(sig.model_paths) == frozenset({"ext:c_0402_1005metric"})


def test_hosted_model_paths_are_not_external_refs() -> None:
    assert gs.external_model_refs(("${STOCKMGR_3D}/ABC.step",)) == frozenset()
    assert gs.hosted_model_names(("${STOCKMGR_3D}/ABC.step", "x/y.wrl")) == ("ABC.step",)


def test_a_footprint_without_pads_has_no_signature() -> None:
    with pytest.raises(gs.NoSignature):
        gs.footprint_signature_text(_fp("logo", []))


@pytest.mark.parametrize("bad", ["inf", "nan", "1e999"])
def test_a_pad_with_a_non_finite_number_has_no_signature(bad) -> None:
    text = (
        '(footprint "X" (layer "F.Cu")\n'
        f'  (pad "1" smd rect (at 0 0 {bad}) (size 1 1) (layers "F.Cu"))\n)\n'
    )
    with pytest.raises(gs.NoSignature):
        gs.footprint_signature_text(text)


def test_unreadable_bytes_have_no_signature() -> None:
    with pytest.raises(gs.NoSignature):
        gs.footprint_signature(b"(footprint")
    with pytest.raises(gs.NoSignature):
        gs.symbol_signature(b"not a symbol")


def _sym(name, pins, ref="R"):
    body = " ".join(
        f'(pin {kind} line (at 0 {i} 270) (length 1) (name "{pname}") (number "{num}"))'
        for i, (num, pname, kind) in enumerate(pins)
    )
    return (
        f'(symbol "{name}" (property "Reference" "{ref}" (at 0 0 0)) '
        f'(property "Value" "{name}" (at 0 0 0)) '
        f'(symbol "{name}_0_1" (rectangle (start -1 -1) (end 1 1))) '
        f'(symbol "{name}_1_1" {body}))'
    ).encode()


PASSIVE = [("1", "~", "passive"), ("2", "~", "passive")]


def test_symbols_with_the_same_pins_and_reference_share_a_signature() -> None:
    a = gs.symbol_signature(_sym("R_10k_0402", PASSIVE))
    b = gs.symbol_signature(_sym("R_1M_0402", PASSIVE))
    assert a.digest == b.digest
    assert a.pin_count == 2


def test_pin_positions_take_part() -> None:
    # Swapping which end pin 1 sits at is a different drawing.
    a = gs.symbol_signature(_sym("x", PASSIVE))
    b = gs.symbol_signature(_sym("x", list(reversed(PASSIVE))))
    assert a.digest != b.digest


def test_a_capacitor_symbol_never_matches_a_resistor_symbol() -> None:
    r = gs.symbol_signature(_sym("R_10k", PASSIVE, ref="R"))
    c = gs.symbol_signature(_sym("C_100n", PASSIVE, ref="C"))
    assert r.digest != c.digest


@pytest.mark.parametrize(
    "pins",
    [
        [("1", "A", "passive"), ("2", "~", "passive")],
        [("1", "~", "input"), ("2", "~", "passive")],
        [("1", "~", "passive"), ("3", "~", "passive")],
    ],
)
def test_pin_name_type_and_number_take_part(pins) -> None:
    base = gs.symbol_signature(_sym("x", PASSIVE))
    assert gs.symbol_signature(_sym("x", pins)).digest != base.digest


# ---------------------------------------------------------------------
# KiCad-shaped Device symbols: the pins of several canonical symbols are
# identical, and only the drawing tells them apart.
# ---------------------------------------------------------------------

_STROKE = "(stroke (width 0.254) (type default)) (fill (type none))"


def _kicad_sym(name: str, ref: str, pins: list[tuple[str, str, str]], graphics: str) -> bytes:
    """A Device-library-shaped symbol: `pins` are (number, name, `at`)."""
    body = " ".join(
        f'(pin passive line (at {at}) (length 2.54) '
        f'(name "{pname}" (effects (font (size 1.27 1.27)))) '
        f'(number "{num}" (effects (font (size 1.27 1.27)))))'
        for num, pname, at in pins
    )
    return (
        f'(symbol "{name}" (pin_numbers hide) (in_bom yes) (on_board yes) '
        f'(property "Reference" "{ref}" (at 0.635 2.54 0) (effects (font (size 1.27 1.27)))) '
        f'(property "Value" "{name}" (at 0.635 -2.54 0) (effects (font (size 1.27 1.27)))) '
        f'(symbol "{name}_0_1" {graphics}) '
        f'(symbol "{name}_1_1" {body}))'
    ).encode()


_CAP_PINS = [("1", "~", "0 3.81 270"), ("2", "~", "0 -3.81 90")]
_DIODE_PINS = [("1", "K", "-3.81 0 0"), ("2", "A", "3.81 0 180")]
_FUSE_PINS = [("1", "~", "0 3.81 270"), ("2", "~", "0 -3.81 90")]
_TRIANGLE = f"(polyline (pts (xy 1.27 1.27) (xy 1.27 -1.27) (xy -1.27 0) (xy 1.27 1.27)) {_STROKE})"
_WIRE = f"(polyline (pts (xy 1.27 0) (xy -1.27 0)) {_STROKE})"

KICAD_SYMBOLS: dict[str, bytes] = {
    "C": _kicad_sym("C", "C", _CAP_PINS, (
        f"(polyline (pts (xy -2.032 -0.762) (xy 2.032 -0.762)) {_STROKE}) "
        f"(polyline (pts (xy -2.032 0.762) (xy 2.032 0.762)) {_STROKE})"
    )),
    "C_Polarized": _kicad_sym("C_Polarized", "C", _CAP_PINS, (
        f"(rectangle (start -2.286 0.508) (end 2.286 1.016) {_STROKE}) "
        f"(polyline (pts (xy -1.778 2.286) (xy -0.762 2.286)) {_STROKE}) "
        f"(polyline (pts (xy -1.27 2.794) (xy -1.27 1.778)) {_STROKE}) "
        "(rectangle (start 2.286 -0.508) (end -2.286 -1.016) "
        "(stroke (width 0) (type default)) (fill (type outline)))"
    )),
    "D": _kicad_sym("D", "D", _DIODE_PINS, (
        f"(polyline (pts (xy -1.27 1.27) (xy -1.27 -1.27)) {_STROKE}) {_WIRE} {_TRIANGLE}"
    )),
    "D_Schottky": _kicad_sym("D_Schottky", "D", _DIODE_PINS, (
        "(polyline (pts (xy -1.905 0.635) (xy -1.905 1.27) (xy -1.27 1.27) (xy -1.27 -1.27) "
        f"(xy -0.635 -1.27) (xy -0.635 -0.635)) {_STROKE}) {_WIRE} {_TRIANGLE}"
    )),
    "D_Zener": _kicad_sym("D_Zener", "D", _DIODE_PINS, (
        f"(polyline (pts (xy -1.27 -1.27) (xy -1.27 1.27) (xy -0.762 1.27)) {_STROKE}) "
        f"{_WIRE} {_TRIANGLE}"
    )),
    "LED": _kicad_sym("LED", "D", _DIODE_PINS, (
        f"(polyline (pts (xy -1.27 -1.27) (xy -1.27 1.27)) {_STROKE}) {_WIRE} {_TRIANGLE} "
        f"(polyline (pts (xy -3.048 -0.762) (xy -4.572 -2.286) (xy -3.81 -2.286)) {_STROKE}) "
        f"(polyline (pts (xy -1.778 -0.762) (xy -3.302 -2.286) (xy -2.54 -2.286)) {_STROKE})"
    )),
    "Fuse": _kicad_sym("Fuse", "F", _FUSE_PINS, (
        f"(rectangle (start -0.762 -2.54) (end 0.762 2.54) {_STROKE}) "
        f"(polyline (pts (xy 0 2.54) (xy 0 -2.54)) {_STROKE})"
    )),
    "Polyfuse": _kicad_sym("Polyfuse", "F", _FUSE_PINS, (
        f"(rectangle (start -0.762 2.54) (end 0.762 -2.54) {_STROKE}) "
        f"(polyline (pts (xy 0 2.54) (xy 0 -2.54)) {_STROKE}) "
        f"(polyline (pts (xy -1.524 2.54) (xy -1.524 1.524) (xy 1.524 -1.524) (xy 1.524 -2.54)) "
        f"{_STROKE})"
    )),
}


@pytest.mark.parametrize(
    "names",
    [("C", "C_Polarized"), ("D", "D_Schottky", "D_Zener", "LED"), ("Fuse", "Polyfuse")],
    ids=["capacitors", "diodes", "fuses"],
)
def test_canonical_symbols_with_identical_pins_are_told_apart_by_their_drawing(names) -> None:
    digests = {gs.symbol_signature(KICAD_SYMBOLS[n]).digest for n in names}
    assert len(digests) == len(names)


def test_stroke_font_and_value_do_not_take_part() -> None:
    restyled = (
        KICAD_SYMBOLS["C"].decode()
        .replace("(width 0.254)", "(width 0.3)")
        .replace('"Value" "C"', '"Value" "100n"')
        .replace("(size 1.27 1.27)", "(size 1 1)")
    )
    assert (
        gs.symbol_signature(restyled.encode()).digest
        == gs.symbol_signature(KICAD_SYMBOLS["C"]).digest
    )
