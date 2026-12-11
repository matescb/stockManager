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


def test_a_pattern_drawn_rotated_180_degrees_is_the_same_land_pattern() -> None:
    # Pad numbers move WITH the geometry: placing B at 180 degrees on a
    # board gives exactly A's copper, pin 1 on pin 1's pad.
    a = _fp("a", [_pad("1", -0.5, 0), _pad("2", 0.5, 0)])
    b = _fp("b", [_pad("1", 0.5, 0, angle=180), _pad("2", -0.5, 0, angle=180)])
    assert gs.footprint_signature_text(a).digest == gs.footprint_signature_text(b).digest


def test_a_pattern_drawn_rotated_90_degrees_is_the_same_land_pattern() -> None:
    a = _fp("a", [_pad("1", -0.5, 0), _pad("2", 0.5, 0)])
    b = _fp("b", [_pad("1", 0, 0.5, angle=90), _pad("2", 0, -0.5, angle=90)])
    assert gs.footprint_signature_text(a).digest == gs.footprint_signature_text(b).digest


def test_origin_offset_does_not_change_the_signature() -> None:
    a = _fp("a", [_pad("1", -0.5, 0), _pad("2", 0.5, 0)])
    b = _fp("b", [_pad("1", 0, 0), _pad("2", 1.0, 0)])  # origin on pad 1
    assert gs.footprint_signature_text(a).digest == gs.footprint_signature_text(b).digest


SOIC = [(-2.7, -1.905), (-2.7, -0.635), (-2.7, 0.635), (-2.7, 1.905),
        (2.7, 1.905), (2.7, 0.635), (2.7, -0.635), (2.7, -1.905)]


def test_a_mirrored_chiral_pattern_is_not_the_same_footprint() -> None:
    # Mirroring an SOIC keeps pad 1 on the left but runs the numbering the
    # other way round: no rotation turns one into the other, and merging
    # them would swap the pinout of every board using one of them.
    a = _fp("a", [_pad(str(i + 1), x, y, 1.5, 0.6) for i, (x, y) in enumerate(SOIC)])
    b = _fp("b", [_pad(str(i + 1), x, -y, 1.5, 0.6) for i, (x, y) in enumerate(SOIC)])
    assert gs.footprint_signature_text(a).digest != gs.footprint_signature_text(b).digest


def test_a_mirrored_symmetric_pattern_is_the_same_land_pattern() -> None:
    # Mirroring a two-pad chip pattern IS a 180-degree rotation of it.
    a = _fp("a", [_pad("1", -0.5, 0), _pad("2", 0.5, 0)])
    b = _fp("b", [_pad("1", 0.5, 0), _pad("2", -0.5, 0)])
    assert gs.footprint_signature_text(a).digest == gs.footprint_signature_text(b).digest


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
    b = gs.symbol_signature(_sym("R_1M_0402", list(reversed(PASSIVE))))
    assert a.digest == b.digest
    assert a.pin_count == 2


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
