"""`pad_geometry` — the pads of a `.kicad_mod`, and how far two sets differ.

Pure: no DB. The `footprint-collapse` job flags a part whose own
footprint differs from the package-mapped canonical one by more than a
tolerance, so what is pinned here is the diff it reads: pad count, pad
numbers, the worst pad-size delta and the worst pad-position delta, all
in mm.
"""
from __future__ import annotations

import pytest

from app.domain.eda import pad_geometry
from app.domain.eda.pad_geometry import diff, pads_from_text


def _fp(*pads: str, name: str = "FP") -> str:
    body = "\n".join(f"  {pad}" for pad in pads)
    return f'(footprint "{name}" (layer "F.Cu")\n{body}\n)\n'


def _two_pad(x: float = 0.48, w: float = 0.56, h: float = 0.62) -> str:
    return _fp(
        f'(pad "1" smd roundrect (at {-x} 0) (size {w} {h}) (layers "F.Cu"))',
        f'(pad "2" smd roundrect (at {x} 0) (size {w} {h}) (layers "F.Cu"))',
    )


def test_pads_are_read_with_number_kind_position_and_size():
    pads = pads_from_text(_two_pad())

    assert [(p.number, p.kind, p.shape) for p in pads] == [
        ("1", "smd", "roundrect"),
        ("2", "smd", "roundrect"),
    ]
    assert (pads[0].x, pads[0].y, pads[0].w, pads[0].h) == (-0.48, 0.0, 0.56, 0.62)


def test_a_pad_turned_90_degrees_reports_its_footprint_frame_size():
    """`(at x y 90)` with `(size 0.5 1.0)` covers 1.0 x 0.5 on the board —
    the diff must compare what lands on copper, not the pre-rotation size."""
    (pad,) = pads_from_text(
        _fp('(pad "1" smd rect (at 0 0 90) (size 0.5 1.0) (layers "F.Cu"))')
    )
    assert (pad.w, pad.h) == pytest.approx((1.0, 0.5))


def test_identical_footprints_differ_by_nothing():
    result = diff(pads_from_text(_two_pad()), pads_from_text(_two_pad()))

    assert result.count_old == result.count_new == 2
    assert result.numbers_match
    assert result.max_size_delta == 0.0
    assert result.max_position_delta == 0.0
    assert result.within(0.15)


def test_a_small_pad_change_is_within_the_default_tolerance():
    result = diff(
        pads_from_text(_two_pad(x=0.48, w=0.56)),
        pads_from_text(_two_pad(x=0.50, w=0.60)),
    )

    assert result.max_size_delta == pytest.approx(0.04)
    assert result.max_position_delta == pytest.approx(0.02)
    assert result.within(0.15)


def test_a_different_body_size_exceeds_the_tolerance():
    """0402 vs 0603 pads: the canonical footprint would not fit the part."""
    result = diff(
        pads_from_text(_two_pad(x=0.48, w=0.56, h=0.62)),
        pads_from_text(_two_pad(x=0.775, w=0.75, h=0.9)),
    )

    assert result.max_position_delta == pytest.approx(0.295)
    assert result.max_size_delta == pytest.approx(0.28)
    assert not result.within(0.15)


def test_a_different_pad_count_never_matches():
    three = _fp(
        '(pad "1" smd rect (at -1 0) (size 1 1) (layers "F.Cu"))',
        '(pad "2" smd rect (at 1 0) (size 1 1) (layers "F.Cu"))',
        '(pad "3" smd rect (at 0 1) (size 1 1) (layers "F.Cu"))',
    )
    result = diff(pads_from_text(_two_pad()), pads_from_text(three))

    assert (result.count_old, result.count_new) == (2, 3)
    assert not result.numbers_match
    assert result.max_size_delta is None
    assert not result.within(10.0)


def test_same_count_but_different_numbers_never_matches():
    renumbered = _fp(
        '(pad "A" smd roundrect (at -0.48 0) (size 0.56 0.62) (layers "F.Cu"))',
        '(pad "K" smd roundrect (at 0.48 0) (size 0.56 0.62) (layers "F.Cu"))',
    )
    result = diff(pads_from_text(_two_pad()), pads_from_text(renumbered))

    assert not result.numbers_match
    assert not result.within(10.0)


def test_repeated_pad_numbers_are_paired_by_position():
    """A thermal pad split into several `"5"` pads: listing order must not
    decide which pairs with which."""
    old = _fp(
        '(pad "5" smd rect (at -1 0) (size 1 1) (layers "F.Cu"))',
        '(pad "5" smd rect (at 1 0) (size 1 1) (layers "F.Cu"))',
    )
    new = _fp(
        '(pad "5" smd rect (at 1 0) (size 1 1) (layers "F.Cu"))',
        '(pad "5" smd rect (at -1 0) (size 1 1) (layers "F.Cu"))',
    )
    assert diff(pads_from_text(old), pads_from_text(new)).max_position_delta == 0.0


def test_unreadable_text_raises_a_geometry_error():
    with pytest.raises(pad_geometry.PadGeometryError):
        pads_from_text("(footprint")


def test_a_footprint_with_no_pads_raises_a_geometry_error():
    with pytest.raises(pad_geometry.PadGeometryError):
        pads_from_text(_fp('(fp_text reference "REF**" (at 0 0) (layer "F.SilkS"))'))


@pytest.mark.parametrize("bad", ["inf", "-inf", "nan", "1e999"])
@pytest.mark.parametrize(
    "template",
    [
        '(pad "1" smd rect (at 0 0 {bad}) (size 1 1) (layers "F.Cu"))',
        '(pad "1" smd rect (at {bad} 0) (size 1 1) (layers "F.Cu"))',
        '(pad "1" smd rect (at 0 0) (size 1 {bad}) (layers "F.Cu"))',
    ],
)
def test_a_pad_with_a_non_finite_number_is_a_geometry_error(template, bad):
    """`round(inf)` raises OverflowError; the jobs that read pads walk
    every workspace, so the footprint must read as unreadable instead."""
    with pytest.raises(pad_geometry.PadGeometryError):
        pads_from_text(_fp(template.format(bad=bad)))
