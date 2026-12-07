"""What a part's CATEGORY supplies for its KiCad symbol and footprint.

`kicad_library.py` resolves each slot from the part first (its external
ref, then the entry it hosts). When the part has nothing of its own, this
module answers from the category tree (ADR-0037):

Symbol — walk the part's category, then its ancestors, nearest first.
The FIRST category that names a symbol at all wins, and on that category
a hosted `default_symbol_id` outranks the text `default_symbol_ref`:

* ``category`` — the hosted symbol (active, this workspace), referenced
  through `kicad_refs.symbol_ref` with the slug of the SYMBOL's own
  category, the same rule the part's own hosted symbol follows;
* ``category_text`` — the `LibNick:Entry` text.

Nearest-wins rather than "any hosted default anywhere above beats any
text default": a leaf that says `Device:C_Polarized` must not be
overruled by a hosted non-polarised `C` on its root.

Footprint — two walks, in this order:

* ``package_map`` — the part's `package` spec, as `package_code`
  candidates, looked up in `category_package_footprints` on the category,
  then its ancestors; the nearest category that maps ANY candidate wins,
  and within one category the first candidate does;
* ``category_text`` — the nearest `default_footprint_ref`.

The package map outranks a text default at any distance: it is chosen
from the part's own package, the text default is a guess for the whole
category.

Archived rows do not resolve, the same rule as the rest of the KiCad
surface: an archived ancestor stops the walk (it is absent from the map),
and an archived hosted symbol or mapped footprint is skipped as if the
row named nothing.

**Queries.** `load` is called once per page and costs at most three, none
per part: the workspace's active categories (only when a category on the
page has a parent), the hosted default symbols (only when some category
in the walk names one) and the package map (only when the caller says a
part on the page may need it).
"""
from __future__ import annotations

from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol
from uuid import UUID

from sqlalchemy import and_, select
from sqlalchemy.orm import Session, aliased

from app.domain.categories.models import CategoryPackageFootprint, PartCategory
from app.domain.eda import kicad_refs
from app.domain.eda.models import EdaFootprint, EdaSymbol

__all__ = [
    "SOURCE_PART_EXTERNAL",
    "SOURCE_PART",
    "SOURCE_CATEGORY",
    "SOURCE_PACKAGE_MAP",
    "SOURCE_CATEGORY_TEXT",
    "SOURCE_NONE",
    "SOURCES",
    "Resolved",
    "CadDefaults",
    "EMPTY",
    "load",
    "load_for_rows",
]

SOURCE_PART_EXTERNAL = "part_external"
SOURCE_PART = "part"
SOURCE_CATEGORY = "category"
SOURCE_PACKAGE_MAP = "package_map"
SOURCE_CATEGORY_TEXT = "category_text"
SOURCE_NONE = "none"
SOURCES = (
    SOURCE_PART_EXTERNAL,
    SOURCE_PART,
    SOURCE_CATEGORY,
    SOURCE_PACKAGE_MAP,
    SOURCE_CATEGORY_TEXT,
    SOURCE_NONE,
)


@dataclass(frozen=True)
class Resolved:
    """One slot's answer: the ref KiCad is given, where it came from, the
    hosted row behind it (None for a text ref), and — for a package-map
    hit — the package code that matched."""

    ref: str | None
    source: str
    hosted: EdaSymbol | EdaFootprint | None = None
    package: str | None = None
    category_id: UUID | None = None


NOTHING = Resolved(ref=None, source=SOURCE_NONE)


@dataclass(frozen=True)
class _CategoryCad:
    parent_id: UUID | None
    default_symbol_id: UUID | None
    default_symbol_ref: str | None
    default_footprint_ref: str | None


@dataclass(frozen=True)
class CadDefaults:
    """The category-side inputs for one page of parts, already loaded."""

    categories: Mapping[UUID, _CategoryCad] = field(default_factory=dict)
    # symbol id -> (row, slug of the symbol's own active category)
    symbols: Mapping[UUID, tuple[EdaSymbol, str | None]] = field(default_factory=dict)
    # category id -> {package code (upper) -> (footprint, its slug)}
    packages: Mapping[UUID, Mapping[str, tuple[EdaFootprint, str | None]]] = field(
        default_factory=dict
    )

    def _chain(self, category_id: UUID | None) -> Iterator[tuple[UUID, _CategoryCad]]:
        """The category, then its ancestors; stops at an absent (archived
        or foreign) row and at a cycle."""
        seen: set[UUID] = set()
        current = category_id
        while current is not None and current not in seen:
            cad = self.categories.get(current)
            if cad is None:
                return
            seen.add(current)
            yield current, cad
            current = cad.parent_id

    def symbol(self, category_id: UUID | None) -> Resolved:
        for cid, cad in self._chain(category_id):
            hosted = self.symbols.get(cad.default_symbol_id) if cad.default_symbol_id else None
            if hosted is not None:
                row, slug = hosted
                return Resolved(
                    ref=kicad_refs.symbol_ref(row, slug),
                    source=SOURCE_CATEGORY,
                    hosted=row,
                    category_id=cid,
                )
            if cad.default_symbol_ref:
                return Resolved(
                    ref=cad.default_symbol_ref,
                    source=SOURCE_CATEGORY_TEXT,
                    category_id=cid,
                )
        return NOTHING

    def footprint(self, category_id: UUID | None, codes: Sequence[str]) -> Resolved:
        if codes:
            wanted = [code.upper() for code in codes]
            for cid, _cad in self._chain(category_id):
                mapped = self.packages.get(cid)
                if not mapped:
                    continue
                for code, key in zip(codes, wanted, strict=True):
                    hit = mapped.get(key)
                    if hit is not None:
                        row, slug = hit
                        return Resolved(
                            ref=kicad_refs.footprint_ref(row, slug),
                            source=SOURCE_PACKAGE_MAP,
                            hosted=row,
                            package=code,
                            category_id=cid,
                        )
        for cid, cad in self._chain(category_id):
            if cad.default_footprint_ref:
                return Resolved(
                    ref=cad.default_footprint_ref,
                    source=SOURCE_CATEGORY_TEXT,
                    category_id=cid,
                )
        return NOTHING


EMPTY = CadDefaults()


def _own(category: PartCategory) -> _CategoryCad:
    return _CategoryCad(
        parent_id=category.parent_id,
        default_symbol_id=category.default_symbol_id,
        default_symbol_ref=category.default_symbol_ref,
        default_footprint_ref=category.default_footprint_ref,
    )


def _workspace_categories(db: Session, workspace_id: UUID) -> dict[UUID, _CategoryCad]:
    rows = db.execute(
        select(
            PartCategory.id,
            PartCategory.parent_id,
            PartCategory.default_symbol_id,
            PartCategory.default_symbol_ref,
            PartCategory.default_footprint_ref,
        )
        .where(PartCategory.workspace_id == workspace_id)
        .where(PartCategory.archived_at.is_(None))
    ).all()
    return {
        row.id: _CategoryCad(
            parent_id=row.parent_id,
            default_symbol_id=row.default_symbol_id,
            default_symbol_ref=row.default_symbol_ref,
            default_footprint_ref=row.default_footprint_ref,
        )
        for row in rows
    }


def _reachable(categories: Mapping[UUID, _CategoryCad], start: Iterable[UUID]) -> set[UUID]:
    out: set[UUID] = set()
    for category_id in start:
        current: UUID | None = category_id
        while current is not None and current not in out and current in categories:
            out.add(current)
            current = categories[current].parent_id
    return out


def _hosted_symbols(
    db: Session, workspace_id: UUID, symbol_ids: set[UUID]
) -> dict[UUID, tuple[EdaSymbol, str | None]]:
    if not symbol_ids:
        return {}
    own_category = aliased(PartCategory, name="default_symbol_category")
    rows = db.execute(
        select(EdaSymbol, own_category.library_slug)
        .outerjoin(
            own_category,
            and_(
                own_category.id == EdaSymbol.category_id,
                own_category.workspace_id == EdaSymbol.workspace_id,
                own_category.archived_at.is_(None),
            ),
        )
        .where(EdaSymbol.workspace_id == workspace_id)
        .where(EdaSymbol.id.in_(sorted(symbol_ids)))
        .where(EdaSymbol.archived_at.is_(None))
    ).all()
    return {row[0].id: (row[0], row[1]) for row in rows}


def _package_maps(
    db: Session, workspace_id: UUID, category_ids: set[UUID]
) -> dict[UUID, dict[str, tuple[EdaFootprint, str | None]]]:
    if not category_ids:
        return {}
    own_category = aliased(PartCategory, name="mapped_footprint_category")
    rows = db.execute(
        select(
            CategoryPackageFootprint.category_id,
            CategoryPackageFootprint.package,
            EdaFootprint,
            own_category.library_slug,
        )
        .join(
            EdaFootprint,
            and_(
                EdaFootprint.id == CategoryPackageFootprint.footprint_id,
                EdaFootprint.workspace_id == CategoryPackageFootprint.workspace_id,
                EdaFootprint.archived_at.is_(None),
            ),
        )
        .outerjoin(
            own_category,
            and_(
                own_category.id == EdaFootprint.category_id,
                own_category.workspace_id == EdaFootprint.workspace_id,
                own_category.archived_at.is_(None),
            ),
        )
        .where(CategoryPackageFootprint.workspace_id == workspace_id)
        .where(CategoryPackageFootprint.category_id.in_(sorted(category_ids)))
    ).all()
    out: dict[UUID, dict[str, tuple[EdaFootprint, str | None]]] = {}
    for category_id, package, footprint, slug in rows:
        out.setdefault(category_id, {})[package.upper()] = (footprint, slug)
    return out


def load(
    db: Session,
    *,
    workspace_id: UUID,
    categories: Iterable[PartCategory],
    need_symbols: bool,
    need_packages: bool,
) -> CadDefaults:
    """The defaults for a page whose parts sit in `categories`.

    `categories` are the page's ACTIVE categories, already joined onto
    the part rows. `need_symbols` / `need_packages` say whether some part
    on the page lacks its own symbol / footprint; a page where every part
    has both pays nothing.
    """
    page = {category.id: category for category in categories}
    if not page or not (need_symbols or need_packages):
        return EMPTY
    if any(category.parent_id is not None for category in page.values()):
        tree = _workspace_categories(db, workspace_id)
        # A page category missing from the active load cannot happen (the
        # page joins active categories only), but keep it addressable.
        for category_id, category in page.items():
            tree.setdefault(category_id, _own(category))
    else:
        tree = {category_id: _own(category) for category_id, category in page.items()}
    chain_ids = _reachable(tree, page)
    symbol_ids = {
        tree[cid].default_symbol_id
        for cid in chain_ids
        if tree[cid].default_symbol_id is not None
    }
    return CadDefaults(
        categories=tree,
        symbols=_hosted_symbols(db, workspace_id, symbol_ids) if need_symbols else {},
        packages=_package_maps(db, workspace_id, chain_ids) if need_packages else {},
    )


class _Row(Protocol):
    """The slice of `kicad_library._PartRow` the need check reads."""

    config: Any
    symbol: Any
    footprint: Any
    category: PartCategory | None


def _needs(rows: Sequence[_Row]) -> tuple[bool, bool]:
    """Whether any categorised part lacks its own symbol / footprint — the
    only case in which the category defaults are worth loading."""
    need_symbol = need_footprint = False
    for row in rows:
        if row.category is None:
            continue
        config = row.config
        if row.symbol is None and not (config is not None and config.symbol_ref_external):
            need_symbol = True
        if row.footprint is None and not (
            config is not None and config.footprint_ref_external
        ):
            need_footprint = True
    return need_symbol, need_footprint


def load_for_rows(db: Session, *, workspace_id: UUID, rows: Sequence[_Row]) -> CadDefaults:
    """`load` for a page of `kicad_library` rows, needs worked out from them."""
    need_symbols, need_packages = _needs(rows)
    return load(
        db,
        workspace_id=workspace_id,
        categories=[row.category for row in rows if row.category is not None],
        need_symbols=need_symbols,
        need_packages=need_packages,
    )


def resolution_payload(refs: Any | None) -> dict[str, Any]:
    """Where a part's two KiCad slots resolve from, for the part's EDA
    record — REST `GET /api/parts/{id}/eda` and MCP `get_part_eda` alike.

    `refs` is a `kicad_library.PartReferences` (or None for a part the
    lookup did not return). `*_ref_resolved` is exactly what the KiCad
    HTTP library emits; `package_code` is the code a `package_map`
    footprint was matched on.
    """
    if refs is None:
        return {
            "symbol_source": SOURCE_NONE,
            "symbol_ref_resolved": None,
            "footprint_source": SOURCE_NONE,
            "footprint_ref_resolved": None,
            "package_code": None,
        }
    return {
        "symbol_source": refs.symbol_source,
        "symbol_ref_resolved": refs.symbol_ref,
        "footprint_source": refs.footprint_source,
        "footprint_ref_resolved": refs.footprint_ref,
        "package_code": refs.package,
    }
