"""A deterministic identity for a land pattern and for a symbol's pin list.

Parametric CAD plan items 10 and 12 (ADR-0037): two hosted footprints are
the same land pattern when their PADS are the same, whatever the file is
called, whatever its silkscreen says, and in whatever order or default
orientation the author drew it. The `footprint-dedupe` job groups on this
and the upload routes refuse to mint a twin of an existing entry with it.
It is a pure function of the bytes, so it is cached by content hash.

**Footprint signature.** Every `(pad …)`: number, type (`smd`,
`thru_hole`, …), shape, size, position, drill, copper/mask layers and the
roundrect ratio, rounded to 0.01 mm. Normalisation:

* pad order — the pads are sorted;
* origin — positions are taken relative to the centroid of the pad
  centres, so a vendor that put the origin on pin 1 matches one that put
  it in the middle;
* orientation — the pattern is tried at 0, 90, 180 and 270 degrees and
  the smallest encoding wins. Pad numbers move WITH the geometry, so a
  pattern drawn rotated is the same copper under the same pin numbers;
* a pad's own rotation is folded into its size for the shapes that are
  symmetric under a half turn (a 90-degree rect is a rect with w and h
  swapped).

**Mirroring is NOT a free normalisation.** A mirror image keeps the pad
numbers and reverses their chirality: an SOIC mirrored runs 1-2-3-4 the
other way round, and "merging" it would swap the pinout of every board
that used one of the two. A mirrored pattern therefore matches only when
the mirror image IS one of the rotations — which is the case for every
symmetric two-pad chip pattern (`R_0402` with pad 1 on the right) and is
handled by the rotation step above without a separate rule.

**Symbol signature.** Every pin: number, name, electrical type, unit and
body style; plus the `Reference` prefix (`R`, `C`, `L`, `D` …). Graphics
are ignored, so the prefix is what keeps a resistor and a capacitor
symbol — both two passive pins named `~` — apart.

Parsing is `sexpr` and `pin_pad`'s own readers; this module only walks
the parsed nodes.
"""
from __future__ import annotations

import hashlib
import json
import re
import threading
from dataclasses import dataclass
from typing import Any

from app.domain.eda import kicad_refs, pin_pad, sexpr
from app.domain.eda.model_placement import model_stem

__all__ = [
    "FootprintSignature",
    "NoSignature",
    "SymbolSignature",
    "external_model_refs",
    "footprint_signature",
    "footprint_signature_cached",
    "footprint_signature_text",
    "hosted_model_names",
    "symbol_signature",
    "symbol_signature_cached",
]

# 0.01 mm, per the plan.
_DECIMALS = 2
# Shapes that look the same after a half turn: their angle folds mod 180
# and a quarter turn folds into a w/h swap.
_HALF_TURN_SYMMETRIC = frozenset({"rect", "roundrect", "oval", "circle"})
# Bound the work on an upload: a 5 000-pad footprint is far past any BGA
# this workspace stocks, and the encoding is O(pads × 4).
_MAX_PADS = 5000
_HOSTED_PREFIX = kicad_refs.MODEL_PATH_VAR + "/"
_REF_PREFIX = re.compile(r"^[A-Za-z_#]+")


class NoSignature(ValueError):
    """The bytes have no usable signature: unreadable, no pads, a symbol
    that `extends` another, or past the size limits. Such an entry is
    never grouped and never treated as anyone's twin."""


@dataclass(frozen=True)
class FootprintSignature:
    digest: str
    pad_count: int
    #: The `(model …)` paths in the bytes, file order.
    model_paths: tuple[str, ...]


@dataclass(frozen=True)
class SymbolSignature:
    digest: str
    pin_count: int
    reference: str


# ---------------------------------------------------------------------
# Footprints
# ---------------------------------------------------------------------


def _r(value: float) -> float:
    # `+ 0.0` folds -0.0 into 0.0 so a mirrored zero encodes the same.
    return round(value, _DECIMALS) + 0.0


def _child(node: list, name: str) -> list | None:
    return next((c for c in node if isinstance(c, list) and sexpr.head(c) == name), None)


def _nums(node: list | None, start: int = 1) -> list[float]:
    if node is None:
        return []
    out: list[float] = []
    for atom in node[start:]:
        if isinstance(atom, list):
            break
        try:
            out.append(float(str(atom)))
        except ValueError:
            continue
    return out


def _drill(pad: list) -> tuple[Any, ...]:
    drill = _child(pad, "drill")
    if drill is None:
        return ()
    oval = any(not isinstance(a, list) and str(a) == "oval" for a in drill[1:])
    sizes = _nums([a for a in drill if not (isinstance(a, str) and a == "oval")])
    offset = _nums(_child(drill, "offset"))
    return ("oval" if oval else "round", *(_r(v) for v in sizes), *(_r(v) for v in offset))


def _raw_pads(node: list) -> list[dict[str, Any]]:
    pads: list[dict[str, Any]] = []
    for child in node:
        if not isinstance(child, list) or sexpr.head(child) != "pad" or len(child) < 4:
            continue
        at = _nums(_child(child, "at"))
        size = _nums(_child(child, "size"))
        if len(at) < 2:
            continue
        layers = _child(child, "layers")
        ratio = _nums(_child(child, "roundrect_rratio"))
        shape = str(child[3])
        custom = _child(child, "primitives")
        pads.append(
            {
                "number": str(child[1]),
                "type": str(child[2]),
                "shape": shape,
                "x": at[0],
                "y": at[1],
                "angle": at[2] if len(at) > 2 else 0.0,
                "w": size[0] if size else 0.0,
                "h": size[1] if len(size) > 1 else (size[0] if size else 0.0),
                "drill": _drill(child),
                "layers": tuple(sorted(str(x) for x in layers[1:])) if layers else (),
                "ratio": _r(ratio[0]) if ratio and shape == "roundrect" else None,
                "custom": sexpr.emit(custom) if custom is not None else None,
            }
        )
        if len(pads) > _MAX_PADS:
            raise NoSignature(f"footprint has more than {_MAX_PADS} pads")
    return pads


_TURNS = {
    0: lambda x, y: (x, y),
    90: lambda x, y: (y, -x),
    180: lambda x, y: (-x, -y),
    270: lambda x, y: (-y, x),
}


def _pad_key(pad: dict[str, Any], x: float, y: float, turn: int) -> tuple:
    angle = (pad["angle"] + turn) % 360
    w, h, drill = pad["w"], pad["h"], pad["drill"]
    if pad["shape"] in _HALF_TURN_SYMMETRIC:
        angle %= 180
        if pad["shape"] == "circle":
            angle = 0.0
        elif abs(angle - 90) < 1e-6:
            w, h, angle = h, w, 0.0
            if drill and drill[0] == "oval" and len(drill) >= 3:
                drill = (drill[0], drill[2], drill[1], *drill[3:])
    return (
        pad["number"],
        pad["type"],
        pad["shape"],
        _r(x),
        _r(y),
        round(angle, 1) + 0.0,
        _r(w),
        _r(h),
        drill,
        pad["layers"],
        pad["ratio"],
        pad["custom"],
    )


def _encode(pads: list[dict[str, Any]]) -> str:
    cx = sum(p["x"] for p in pads) / len(pads)
    cy = sum(p["y"] for p in pads) / len(pads)
    encodings = []
    for turn, rotate in _TURNS.items():
        keys = sorted(
            (_pad_key(p, *rotate(p["x"] - cx, p["y"] - cy), turn) for p in pads),
            key=repr,
        )
        encodings.append(json.dumps(keys, separators=(",", ":")))
    return min(encodings)


def footprint_signature_node(node: list) -> FootprintSignature:
    pads = _raw_pads(node)
    if not pads:
        raise NoSignature("footprint has no pads")
    digest = hashlib.sha256(_encode(pads).encode("utf-8")).hexdigest()
    return FootprintSignature(digest, len(pads), tuple(sexpr.model_paths(node)))


def footprint_signature(raw: bytes) -> FootprintSignature:
    try:
        node = pin_pad._parse_footprint(raw)
    except pin_pad.Unreadable as exc:
        raise NoSignature(str(exc)) from exc
    return footprint_signature_node(node)


def footprint_signature_text(text: str) -> FootprintSignature:
    return footprint_signature(text.encode("utf-8"))


def external_model_refs(paths: tuple[str, ...] | list[str]) -> frozenset[str]:
    """3D references that name a file OUTSIDE this workspace (a KiCad stock
    model, a vendor path), by folded file stem: `X.step` and `X.wrl` are
    one model."""
    return frozenset(
        "ext:" + model_stem(p) for p in paths if not p.startswith(_HOSTED_PREFIX)
    )


def hosted_model_names(paths: tuple[str, ...] | list[str]) -> tuple[str, ...]:
    """The datafile names of the `${STOCKMGR_3D}/…` references."""
    return tuple(p[len(_HOSTED_PREFIX):] for p in paths if p.startswith(_HOSTED_PREFIX))


# ---------------------------------------------------------------------
# Symbols
# ---------------------------------------------------------------------


def symbol_signature(raw: bytes) -> SymbolSignature:
    try:
        node = pin_pad._parse_symbol(raw)
        pins = pin_pad.symbol_pins(node)
    except (pin_pad.Unreadable, pin_pad.NotCheckable) as exc:
        raise NoSignature(str(exc)) from exc
    if not pins:
        raise NoSignature("symbol has no pins")
    match = _REF_PREFIX.match(sexpr.get_property(node, "Reference") or "")
    reference = match[0] if match else ""
    rows = sorted(
        {(p.number, p.name, p.type, p.unit, p.style) for p in pins},
        key=lambda r: (pin_pad.natural_key(r[0]), r[1:]),
    )
    payload = json.dumps({"ref": reference, "pins": rows}, separators=(",", ":"))
    digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()
    return SymbolSignature(digest, len({p.number for p in pins}), reference)


# ---------------------------------------------------------------------
# Content-hash cache
# ---------------------------------------------------------------------

# Files are content-addressed, so a sha256 IS the bytes and the answer.
# A bounded insertion-ordered FIFO, the shape `pin_pad.check_cached` uses.
_CACHE_SIZE = 4096
_CACHE: dict[tuple[str, str], Any] = {}
_LOCK = threading.Lock()


def _cached(kind: str, sha: str, load, compute):
    key = (kind, sha)
    with _LOCK:
        if key in _CACHE:
            hit = _CACHE[key]
            if isinstance(hit, NoSignature):
                raise hit
            return hit
    try:
        value = compute(load())
    except NoSignature as exc:
        value = exc
    with _LOCK:
        if len(_CACHE) >= _CACHE_SIZE:
            _CACHE.pop(next(iter(_CACHE)))
        _CACHE[key] = value
    if isinstance(value, NoSignature):
        raise value
    return value


def footprint_signature_cached(sha: str, load) -> FootprintSignature:
    """`footprint_signature(load())`, memoised on the file's sha256.
    `load` may raise OSError (file gone); nothing is cached then."""
    return _cached("footprint", sha, load, footprint_signature)


def symbol_signature_cached(sha: str, load) -> SymbolSignature:
    return _cached("symbol", sha, load, symbol_signature)
