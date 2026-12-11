"""A deterministic identity for a land pattern and for a symbol.

Parametric CAD plan items 10 and 12 (ADR-0037): two hosted footprints are
the same land pattern when their COPPER is the same, in the footprint's
own frame, whatever the file is called, whatever its silkscreen says and
in whatever order the author wrote the pads. The `footprint-dedupe` job
groups on this and the upload routes refuse to mint a twin of an existing
entry with it. It is a pure function of the bytes, so it is cached by
content hash.

**Footprint signature.** Every `(pad …)`: number, type (`smd`,
`thru_hole`, …), shape, size, position, drill, copper/mask layers, the
roundrect ratio, the chamfer and the trapezoid delta, rounded to 0.01 mm;
plus every non-pad item on a copper layer (`fp_poly`, `fp_line`, … on
`*.Cu`) and every footprint `(zone …)`. Normalisation:

* pad order — the pads are sorted;
* a pad's own rotation is folded into its size for the shapes that are
  symmetric under a half turn (a 90-degree rect is a rect with w and h
  swapped) — that is the same copper in the same place.

**The frame is NOT normalised.** Origin and orientation are part of the
identity: a board places a footprint by its anchor and rotation, and
"update footprints from library" keeps both. Folding a pin-1-origin
pattern into a centred one, or a pattern drawn rotated (or mirrored)
into the upright one, would move or turn the copper on every existing
board, and change the pick-and-place rotation. `footprint-collapse`
measures pads in the same raw frame (`pad_geometry.diff`), so the two
jobs agree on what "the same pads" means.

**Symbol signature.** Every pin: number, name, electrical type, unit,
body style and position; plus the `Reference` prefix (`R`, `C`, `L`,
`D` …) and the drawing — every `polyline`, `rectangle`, `circle`, `arc`,
`bezier` and `text` of the body, rounded, with stroke and font styling
dropped. Pins alone do not say what a symbol means: KiCad's `C` and
`C_Polarized` both have two passive pins named `~`, and `D`,
`D_Schottky`, `D_Zener` and `LED` all have `K` / `A`. Only the drawing
tells a polarised capacitor or a Zener from the plain one. Properties
(value, footprint, datasheet) are not part of it.

Parsing is `sexpr` and `pin_pad`'s own readers, and the pads come from
`pad_geometry.read_pads` — the same reader `footprint-collapse` measures
with — so this module only encodes them.
"""
from __future__ import annotations

import hashlib
import json
import re
import threading
from dataclasses import dataclass
from typing import Any

from app.domain.eda import kicad_refs, pad_geometry, pin_pad, sexpr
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
# this workspace stocks.
_MAX_PADS = 5000
# Non-pad items that shape copper, and the nodes that only style an item.
_ITEM_HEADS = frozenset(
    {"fp_line", "fp_rect", "fp_circle", "fp_arc", "fp_poly", "fp_curve"}
)
_ZONE = "zone"
_NOISE = frozenset({"uuid", "tstamp", "locked"})
_SYMBOL_GRAPHICS = frozenset({"polyline", "rectangle", "circle", "arc", "bezier", "text"})
_SYMBOL_NOISE = frozenset({"stroke", "effects", "uuid"})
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


def _raw_pads(node: list) -> list[dict[str, Any]]:
    """`pad_geometry.read_pads` — the one pad reader both footprint jobs
    share — rounded into the fields the signature encodes."""
    try:
        records = pad_geometry.read_pads(node, limit=_MAX_PADS)
    except pad_geometry.PadGeometryError as exc:
        # Too many pads, or a pad with a non-finite number.
        raise NoSignature(str(exc)) from exc
    return [
        {
            "number": r.number,
            "type": r.kind,
            "shape": r.shape,
            "x": r.x,
            "y": r.y,
            "angle": r.angle,
            "w": r.w,
            "h": r.h,
            "drill": (
                (r.drill[0], *(_r(v) for v in r.drill[1:])) if r.drill else ()
            ),
            "layers": r.layers,
            "ratio": (
                _r(r.roundrect_ratio)
                if r.roundrect_ratio is not None and r.shape == "roundrect"
                else None
            ),
            "custom": r.primitives,
            "chamfer": tuple(_r(v) if isinstance(v, float) else v for v in r.chamfer),
            "delta": tuple(_r(v) for v in r.rect_delta),
        }
        for r in records
    ]


def _pad_key(pad: dict[str, Any]) -> tuple:
    angle = pad["angle"] % 360
    w, h, drill = pad["w"], pad["h"], pad["drill"]
    # A chamfered or trapezoid pad is not symmetric under a half turn.
    if pad["shape"] in _HALF_TURN_SYMMETRIC and not pad["chamfer"] and not pad["delta"]:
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
        _r(pad["x"]),
        _r(pad["y"]),
        round(angle, 1) + 0.0,
        _r(w),
        _r(h),
        drill,
        pad["layers"],
        pad["ratio"],
        pad["custom"],
        pad["chamfer"],
        pad["delta"],
    )


def _canon(node: Any, noise: frozenset[str]) -> Any:
    """A node as nested lists of rounded numbers and strings, minus the
    children named in `noise` (ids, styling)."""
    if not isinstance(node, list):
        try:
            return _r(float(str(node)))
        except ValueError:
            return str(node)
    return [_canon(c, noise) for c in node if not (isinstance(c, list) and sexpr.head(c) in noise)]


def _layers(node: list) -> list[str]:
    out: list[str] = []
    for child in node:
        if isinstance(child, list) and sexpr.head(child) in ("layer", "layers"):
            out += [str(a) for a in child[1:] if not isinstance(a, list)]
    return out


def _copper_items(node: list) -> list[str]:
    """Every non-pad item that puts copper on the board, encoded."""
    items = []
    for child in node:
        if not isinstance(child, list):
            continue
        head = sexpr.head(child)
        copper = head in _ITEM_HEADS and any(x.endswith(".Cu") for x in _layers(child))
        if copper or head == _ZONE:
            items.append(json.dumps(_canon(child, _NOISE), separators=(",", ":")))
    return sorted(items)


def _encode(pads: list[dict[str, Any]], items: list[str]) -> str:
    keys = sorted((_pad_key(p) for p in pads), key=repr)
    return json.dumps({"pads": keys, "copper": items}, separators=(",", ":"))


def footprint_signature_node(node: list) -> FootprintSignature:
    pads = _raw_pads(node)
    if not pads:
        raise NoSignature("footprint has no pads")
    encoded = _encode(pads, _copper_items(node))
    digest = hashlib.sha256(encoded.encode("utf-8")).hexdigest()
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


def _coord(text: str) -> float | str:
    try:
        return _r(float(text))
    except ValueError:
        return text


def _symbol_graphics(node: list) -> list[str]:
    """The drawing of the body, per (unit, style), without styling."""
    out: list[str] = []

    def take(parent: list, unit: int, style: int) -> None:
        for child in parent:
            if isinstance(child, list) and sexpr.head(child) in _SYMBOL_GRAPHICS:
                body = json.dumps(_canon(child, _SYMBOL_NOISE), separators=(",", ":"))
                out.append(f"{unit}/{style}/{body}")

    take(node, 0, 0)
    for child in node:
        if isinstance(child, list) and sexpr.head(child) == sexpr.SYMBOL_ROOT and len(child) > 1:
            take(child, *pin_pad._unit_of(str(child[1])))
    return sorted(out)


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
        {
            (p.number, p.name, p.type, p.unit, p.style, _coord(p.at[0]), _coord(p.at[1]))
            for p in pins
        },
        key=lambda r: (pin_pad.natural_key(r[0]), repr(r[1:])),
    )
    payload = json.dumps(
        {"ref": reference, "pins": rows, "graphics": _symbol_graphics(node)},
        separators=(",", ":"),
    )
    digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()
    return SymbolSignature(digest, len({p.number for p in pins}), reference)


# ---------------------------------------------------------------------
# Content-hash cache
# ---------------------------------------------------------------------

# Files are content-addressed, so a sha256 IS the bytes and the answer.
# A bounded insertion-ordered FIFO, the shape `pin_pad.check_cached` uses.
# Sized past any hosted library this deployment holds (a few hundred
# bytes an entry): the upload twin check reads every active entry of a
# kind, and a FIFO smaller than the library would evict every entry
# before its next use and re-parse the whole library on every upload.
_CACHE_SIZE = 65536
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
