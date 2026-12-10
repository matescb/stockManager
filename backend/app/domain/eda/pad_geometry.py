"""The pads of a `.kicad_mod`, and how far two footprints' pads differ.

Pure: no DB, no I/O. The `footprint-collapse` job (plan Phase 3 item 9)
compares a part's own footprint with the package-mapped canonical one
before it lets the map take over, and flags the part when the copper
would move. This module is the measurement:

* `pads` reads every `(pad …)` — number, kind (`smd` / `thru_hole` / …),
  shape, centre and size in mm. The size is the footprint-frame size: a
  pad at 90° or 270° has its width and height swapped, because that is
  what lands on the board.
* `diff` pairs the two sets by pad number (a number used more than once —
  a split thermal pad — pairs in position order) and reports the pad
  counts, whether the numbers agree, and the worst size and position
  delta over the pairs.

Parsing reuses `model_fit`'s s-expression helpers, the same reading of a
pad's `at` / `size` the 3D-model fit uses. A sibling geometry signature
(plan item 10) reads the same nodes; the two are meant to share one pad
reader once both exist.
"""
from __future__ import annotations

import math
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from app.domain.eda import sexpr
from app.domain.eda.model_fit import _find, _num

__all__ = [
    "DEFAULT_TOLERANCE_MM",
    "Pad",
    "PadDiff",
    "PadGeometryError",
    "diff",
    "pads",
    "pads_from_text",
]

#: The job's default: a delta at or below this is the same land pattern
#: drawn by a different hand (IPC density levels differ by ~0.05-0.1 mm),
#: above it the part may not sit on the canonical pads.
DEFAULT_TOLERANCE_MM = 0.15

# Deltas are reported to the micrometre; float noise below that is not a
# difference an operator should read.
_DECIMALS = 4


class PadGeometryError(ValueError):
    """The text carries no readable pads."""


@dataclass(frozen=True)
class Pad:
    number: str
    kind: str
    shape: str
    x: float
    y: float
    w: float
    h: float


@dataclass(frozen=True)
class PadDiff:
    """How two pad sets differ. The deltas are None when the sets cannot
    be paired (different counts or numbers)."""

    count_old: int
    count_new: int
    numbers_match: bool
    max_size_delta: float | None
    max_position_delta: float | None

    def within(self, tolerance: float) -> bool:
        """Whether the canonical pads may stand in for the old ones."""
        if not self.numbers_match:
            return False
        assert self.max_size_delta is not None and self.max_position_delta is not None
        return self.max_size_delta <= tolerance and self.max_position_delta <= tolerance


def _pad(node: list) -> Pad | None:
    at, size = _find(node, "at"), _find(node, "size")
    if not at or len(at) < 3:
        return None
    try:
        x, y = _num(at[1]), _num(at[2])
        angle = _num(at[3]) if len(at) > 3 else 0.0
        w, h = (_num(size[1]), _num(size[2])) if size and len(size) > 2 else (0.0, 0.0)
    except ValueError:
        return None
    if round(angle) % 180 == 90:
        w, h = h, w
    return Pad(
        number=str(node[1]) if len(node) > 1 else "",
        kind=str(node[2]) if len(node) > 2 else "",
        shape=str(node[3]) if len(node) > 3 else "",
        x=x,
        y=y,
        w=w,
        h=h,
    )


def pads(node: sexpr.Node) -> tuple[Pad, ...]:
    """Every readable pad of a parsed footprint, in file order."""
    out = []
    for child in node:
        if isinstance(child, list) and sexpr.head(child) == "pad":
            pad = _pad(child)
            if pad is not None:
                out.append(pad)
    return tuple(out)


def pads_from_text(text: str) -> tuple[Pad, ...]:
    """`pads` of a `.kicad_mod` document; raises `PadGeometryError` when
    the text does not parse or has no pads."""
    try:
        node = sexpr.parse(text)
    except sexpr.SexprError as exc:
        raise PadGeometryError(f"unreadable footprint: {exc}") from exc
    found = pads(node)
    if not found:
        raise PadGeometryError("footprint has no pads")
    return found


def _by_number(items: Iterable[Pad]) -> dict[str, list[Pad]]:
    grouped: dict[str, list[Pad]] = {}
    for pad in items:
        grouped.setdefault(pad.number, []).append(pad)
    for group in grouped.values():
        group.sort(key=lambda p: (round(p.x, _DECIMALS), round(p.y, _DECIMALS)))
    return grouped


def diff(old: Sequence[Pad], new: Sequence[Pad]) -> PadDiff:
    """The worst-case difference between two pad sets."""
    old_groups, new_groups = _by_number(old), _by_number(new)
    numbers_match = len(old) == len(new) and {
        number: len(group) for number, group in old_groups.items()
    } == {number: len(group) for number, group in new_groups.items()}
    if not numbers_match:
        return PadDiff(len(old), len(new), False, None, None)

    size = position = 0.0
    for number, group in old_groups.items():
        for a, b in zip(group, new_groups[number], strict=True):
            size = max(size, abs(a.w - b.w), abs(a.h - b.h))
            position = max(position, math.hypot(a.x - b.x, a.y - b.y))
    return PadDiff(
        len(old),
        len(new),
        True,
        round(size, _DECIMALS),
        round(position, _DECIMALS),
    )
