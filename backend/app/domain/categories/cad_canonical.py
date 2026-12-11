"""The canonical CAD library as data the server can read (ADR-0037).

Two TOML files in `data/`, shared with the owner-run upload script
`scripts/cad_canonical_seed.py` (which reads them with its own
standard-library parser, because it runs without the backend's
virtualenv):

* `cad_canonical_entries.toml` — which KiCad entries are canonical and
  which component CLASS each one serves: one symbol per class, and per
  class a `package code -> footprint name` list.
* `cad_canonical_wiring.toml` — which category (by seed path) is wired
  to which class.

Nothing from KiCad itself is here: names only. The `cad-wire` job
(`cad_wire.py`) resolves those names against the workspace's hosted
entries. Pure: no DB; the file read is cached.
"""
from __future__ import annotations

import tomllib
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from app.domain.eda import package_code

__all__ = [
    "ENTRIES_PATH",
    "WIRING_PATH",
    "CanonicalLibrary",
    "CanonicalLibraryError",
    "load_library",
]

DATA_DIR = Path(__file__).with_name("data")
ENTRIES_PATH = DATA_DIR / "cad_canonical_entries.toml"
WIRING_PATH = DATA_DIR / "cad_canonical_wiring.toml"


class CanonicalLibraryError(ValueError):
    """The committed entry list or wiring is inconsistent."""


@dataclass(frozen=True)
class CanonicalLibrary:
    kicad_version: str
    classes: dict[str, str]
    #: class -> the symbol name that is that class's category default.
    symbols: dict[str, str]
    #: class -> ((package code, footprint name), …), codes normalised the
    #: way `category_package_footprints.package` stores them.
    footprints: dict[str, tuple[tuple[str, str], ...]]
    #: (category path, class), in file order.
    wiring: tuple[tuple[str, str], ...]


def _symbols(data: dict, classes: dict[str, str], problems: list[str]) -> dict[str, str]:
    symbols: dict[str, str] = {}
    for raw in data.get("symbol", []):
        for cls in raw.get("classes", ()):
            if cls not in classes:
                problems.append(f"symbol {raw['name']}: unknown class {cls!r}")
            elif cls in symbols:
                problems.append(
                    f"class {cls!r} has more than one symbol: {symbols[cls]}, {raw['name']}"
                )
            else:
                symbols[cls] = raw["name"]
    return symbols


def _footprints(
    data: dict, classes: dict[str, str], problems: list[str]
) -> dict[str, tuple[tuple[str, str], ...]]:
    out: dict[str, dict[str, str]] = {}
    for raw in data.get("footprint", []):
        name = raw["name"]
        for cls in raw.get("classes", ()):
            if cls not in classes:
                problems.append(f"footprint {name}: unknown class {cls!r}")
                continue
            mapped = out.setdefault(cls, {})
            for package in raw.get("packages", ()):
                code = package_code.normalize(package)
                if code is None:
                    problems.append(f"footprint {name}: {package!r} is not a package code")
                elif code.upper() in {key.upper() for key in mapped}:
                    problems.append(f"class {cls!r} maps package {package} twice")
                else:
                    mapped[code] = name
    return {cls: tuple(mapped.items()) for cls, mapped in out.items()}


@lru_cache(maxsize=4)
def load_library(
    entries_path: Path = ENTRIES_PATH, wiring_path: Path = WIRING_PATH
) -> CanonicalLibrary:
    """Parse and validate both files. Raises `CanonicalLibraryError`."""
    data = tomllib.loads(entries_path.read_text(encoding="utf-8"))
    wiring_data = tomllib.loads(wiring_path.read_text(encoding="utf-8"))
    classes = {str(k): str(v) for k, v in data.get("classes", {}).items()}
    problems: list[str] = []
    symbols = _symbols(data, classes, problems)
    footprints = _footprints(data, classes, problems)
    wiring = tuple(
        (str(path), str(cls)) for path, cls in wiring_data.get("categories", {}).items()
    )
    problems += [
        f"wiring {path!r}: unknown class {cls!r}" for path, cls in wiring if cls not in classes
    ]
    if problems:
        raise CanonicalLibraryError("canonical library is invalid:\n  " + "\n  ".join(problems))
    return CanonicalLibrary(
        kicad_version=str(data.get("kicad_version", "?")),
        classes=classes,
        symbols=symbols,
        footprints=footprints,
        wiring=wiring,
    )
