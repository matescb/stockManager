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

`read_pads` is THE pad reader for both footprint jobs: it returns every
field a `(pad …)` carries that either consumer needs (`PadRecord`), and
`geometry_signature` (plan items 10 and 12: `footprint-dedupe` and the
upload twin check) encodes the same records `pads` measures here. One
reading, so the two jobs cannot disagree about what a footprint's pads
are.
"""
from __future__ import annotations

import math
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from app.domain.eda import sexpr

__all__ = [
    "DEFAULT_TOLERANCE_MM",
    "Pad",
    "PadDiff",
    "PadGeometryError",
    "PadRecord",
    "TooManyPads",
    "diff",
    "pads",
    "pads_from_text",
    "read_pads",
]

#: The job's default: a delta at or below this is the same land pattern
#: drawn by a different hand (IPC density levels differ by ~0.05-0.1 mm),
#: above it the part may not sit on the canonical pads.
DEFAULT_TOLERANCE_MM = 0.15

# Deltas are reported to the micrometre; float noise below that is not a
# difference an operator should read.
_DECIMALS = 4


class PadGeometryError(ValueError):
    """The text carries no readable pads, or a pad that cannot be measured."""


class TooManyPads(PadGeometryError):
    """More pads than `read_pads`' `limit`."""


@dataclass(frozen=True)
class PadRecord:
    """Everything one `(pad …)` node says about its copper, unrounded.

    `angle` is the pad's own rotation as drawn; `w` / `h` are its size
    BEFORE that rotation (a one-number size is square). `drill` is
    `("round" | "oval", *sizes, *offset)` or `()` for an SMD pad.
    `primitives` is the emitted custom-shape body, or None. `chamfer` is
    `(ratio, *corners)` of a chamfered rect, `()` without one; `rect_delta`
    the trapezoid's `(dx, dy)`, `()` without one.
    """

    number: str
    kind: str
    shape: str
    x: float
    y: float
    angle: float
    w: float
    h: float
    drill: tuple
    layers: tuple[str, ...]
    roundrect_ratio: float | None
    primitives: str | None
    chamfer: tuple = ()
    rect_delta: tuple[float, ...] = ()


def _child(node: list, name: str) -> list | None:
    return next((c for c in node if isinstance(c, list) and sexpr.head(c) == name), None)


def _nums(node: list | None) -> list[float]:
    """The leading numeric atoms of a node (`(at 1 2 90 unlocked)` → 1, 2,
    90); a non-numeric atom is skipped, a nested list ends the run."""
    if node is None:
        return []
    out: list[float] = []
    for atom in node[1:]:
        if isinstance(atom, list):
            break
        try:
            out.append(float(str(atom)))
        except ValueError:
            continue
    return out


def _drill(pad: list) -> tuple:
    drill = _child(pad, "drill")
    if drill is None:
        return ()
    oval = any(not isinstance(a, list) and str(a) == "oval" for a in drill[1:])
    sizes = _nums([a for a in drill if not (isinstance(a, str) and a == "oval")])
    offset = _nums(_child(drill, "offset"))
    return ("oval" if oval else "round", *sizes, *offset)


def _record(node: list) -> PadRecord | None:
    if len(node) < 4:
        return None
    at = _nums(_child(node, "at"))
    if len(at) < 2:
        return None
    size = _nums(_child(node, "size"))
    layers = _child(node, "layers")
    ratio = _nums(_child(node, "roundrect_rratio"))
    custom = _child(node, "primitives")
    chamfer_ratio = _nums(_child(node, "chamfer_ratio"))
    corners = _child(node, "chamfer")
    rect_delta = _nums(_child(node, "rect_delta"))
    # `float()` reads "inf", "nan" and "1e999". Nothing downstream can
    # measure such a pad (`round(inf)` raises OverflowError), and one
    # hostile upload must not take down a job that walks every workspace:
    # the footprint is unreadable, which every caller already reports.
    if not all(map(math.isfinite, (*at, *size, *ratio, *chamfer_ratio, *rect_delta))):
        raise PadGeometryError(f"pad {node[1]!s:.40} has a non-finite number")
    return PadRecord(
        number=str(node[1]),
        kind=str(node[2]),
        shape=str(node[3]),
        x=at[0],
        y=at[1],
        angle=at[2] if len(at) > 2 else 0.0,
        w=size[0] if size else 0.0,
        h=size[1] if len(size) > 1 else (size[0] if size else 0.0),
        drill=_drill(node),
        layers=tuple(sorted(str(x) for x in layers[1:])) if layers else (),
        roundrect_ratio=ratio[0] if ratio else None,
        primitives=sexpr.emit(custom) if custom is not None else None,
        chamfer=(
            (chamfer_ratio[0] if chamfer_ratio else 0.0,
             *sorted(str(a) for a in corners[1:] if not isinstance(a, list)))
            if corners is not None
            else ()
        ),
        rect_delta=tuple(rect_delta),
    )


def read_pads(node: sexpr.Node, *, limit: int | None = None) -> tuple[PadRecord, ...]:
    """Every readable `(pad …)` of a parsed footprint, in file order.

    A pad with no position or no number/type/shape is skipped. Raises
    `TooManyPads` past `limit`, so an upload cannot buy unbounded work,
    and `PadGeometryError` for a pad with a non-finite coordinate.
    """
    out: list[PadRecord] = []
    for child in node:
        if not (isinstance(child, list) and sexpr.head(child) == "pad"):
            continue
        record = _record(child)
        if record is None:
            continue
        out.append(record)
        if limit is not None and len(out) > limit:
            raise TooManyPads(f"footprint has more than {limit} pads")
    return tuple(out)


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


def _measured(record: PadRecord) -> Pad:
    w, h = record.w, record.h
    # The footprint-frame size: a quarter-turned pad lands h × w.
    if round(record.angle) % 180 == 90:
        w, h = h, w
    return Pad(
        number=record.number,
        kind=record.kind,
        shape=record.shape,
        x=record.x,
        y=record.y,
        w=w,
        h=h,
    )


def pads(node: sexpr.Node) -> tuple[Pad, ...]:
    """Every readable pad of a parsed footprint, in file order."""
    return tuple(_measured(record) for record in read_pads(node))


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
