"""Which hosted footprints / symbols are the same entry (plan items 10, 12).

`geometry_signature` says whether two FILES describe the same land
pattern or pin list. This module adds the two things only the database
knows, and the rule that combines them:

* **the 3D model reference** — a footprint's `(model …)` paths in the
  bytes, plus the files linked to it in `eda_footprint_models`, compared
  by content (`file:<sha256>`) for hosted models and by folded file stem
  (`ext:<stem>`) for a KiCad stock or vendor path;
* **the class** — what kind of component the entry serves, read off every
  category that points at it: the entry's own library category, the
  categories of the parts that use it, and (footprints) the package map
  or (symbols) the category default symbol. A category path maps to a
  class through `spec_class.component_class_for`; one outside that table
  is its own class, named by its root.

Two entries are duplicates only when signature AND model reference AND
class set are all equal. The owner's rule is the reason class is in the
key: a capacitor footprint and a resistor footprint with identical pads
are two entries, each with its own body, and nothing here ever merges or
shares them. An entry with NO class (unused, unfiled) is never grouped by
the job — nothing says what it is — and neither is one whose only class
is a category root no class noun names (`other:passives`), where a
resistor and a capacitor would share the class. Two further guards:

* **two `canonical` entries are never one entry.** The canonical library
  is one entry per class by construction (`C` and `C_Polarized`, `D` and
  `D_Zener`); a geometry match between two of them says the signature
  missed something, not that one is redundant;
* **polarity** — see `polar_path`: a two-pad polarised land pattern's
  copper says nothing about which pad the silkscreen marks as cathode/+.

Every query filters on the workspace; every join restates it.
"""
from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from sqlalchemy import and_, select
from sqlalchemy.orm import Session

from app.domain.categories.models import CategoryPackageFootprint, PartCategory
from app.domain.categories.service import category_name_paths
from app.domain.eda import geometry_signature as gs
from app.domain.eda import storage
from app.domain.eda.model_placement import model_stem
from app.domain.eda.models import (
    SOURCE_CANONICAL,
    EdaDatafile,
    EdaFootprint,
    EdaFootprintModel,
    EdaSymbol,
    PartEda,
)
from app.domain.eda.symbol_collapse_rules import POLAR_NAME
from app.domain.parts.models import Part
from app.domain.parts.spec_class import component_class_for

__all__ = [
    "KIND_FOOTPRINT",
    "KIND_SYMBOL",
    "Entry",
    "category_class",
    "class_of_name",
    "find_twin",
    "polar_name",
    "polar_path",
    "keeper_order",
    "existing_twin",
    "load_entries",
]

KIND_FOOTPRINT = "footprint"
KIND_SYMBOL = "symbol"
MODELS = {KIND_FOOTPRINT: EdaFootprint, KIND_SYMBOL: EdaSymbol}
PART_FK = {KIND_FOOTPRINT: PartEda.footprint_id, KIND_SYMBOL: PartEda.symbol_id}
_STORAGE_KIND = {KIND_FOOTPRINT: storage.FOOTPRINT_KIND, KIND_SYMBOL: storage.SYMBOL_KIND}
_MODEL_FILE_KINDS = ("step", "wrl")
OTHER_PREFIX = "other:"
#: A two-terminal land pattern: its copper is symmetric, so only the
#: silkscreen (not compared) says which pad is the cathode / +.
TWO_TERMINAL = 2


@dataclass(frozen=True)
class Entry:
    """One active hosted entry with everything the grouping reads."""

    id: UUID
    name: str
    source: str
    sha256: str
    created_at: datetime | None
    digest: str
    models: frozenset[str]
    classes: frozenset[str]
    #: Parts whose `part_eda` points here (archived parts included: they
    #: are repointed too, so they count).
    parts: int
    #: Pads (footprint) or distinct pin numbers (symbol).
    count: int = 0
    #: A category pointing here is a polarised one (`polar_path`).
    polar: bool = False

    @property
    def key(self) -> tuple[str, frozenset[str], frozenset[str]]:
        return (self.digest, self.models, self.classes)


#: Category words that name a polarised two-terminal part: its pad 1 is
#: the cathode / + by KiCad convention, and the silkscreen says so.
_POLAR_WORDS = re.compile(
    r"\b(?:electrolytic|tantalum|(?<!non-)(?<!non )polari[sz]ed|diodes?|leds?|zener|schottky|tvs"
    r"|rectifiers?)\b",
    re.IGNORECASE,
)


def polar_name(name: str | None) -> bool:
    """Whether an entry name states a polarised part (`CP_…`, `D_…`,
    `LED_…`, `…Polarized…`, `…Tant…`, `…Elec…`)."""
    if not name:
        return False
    bare = name.rsplit(":", 1)[-1]
    return class_of_name(bare) in ("diode", "led") or bool(POLAR_NAME.search(bare))


def polar_path(path: str | None) -> bool:
    """Whether a category path names a polarised part (diode, LED, an
    electrolytic or tantalum capacitor)."""
    return bool(path and _POLAR_WORDS.search(path))


def is_classless(classes: frozenset[str]) -> bool:
    """No class, or a class that is only a category root's name: neither
    says what the entry is (`other:passives` holds resistors AND caps)."""
    return not classes or any(c.startswith(OTHER_PREFIX) for c in classes)


def class_of_path(path: str | None) -> str | None:
    if not path:
        return None
    found = component_class_for(path)
    if found:
        return found
    root = path.split("/", 1)[0].strip().casefold()
    return f"{OTHER_PREFIX}{root}" if root else None


# KiCad's footprint naming puts the class letter first (`R_0402_1005Metric`,
# `C_0603_1608Metric`, `CP_Elec_…`). Longest prefix first: `LED_` before
# `L_` is not ambiguous, but `CP_` must win over `C_`.
_NAME_CLASS_PREFIXES: tuple[tuple[str, str], ...] = (
    ("LED_", "led"),
    ("Fuse_", "fuse"),
    ("CP_", "capacitor"),
    ("C_", "capacitor"),
    ("R_", "resistor"),
    ("L_", "inductor"),
    ("D_", "diode"),
)


def class_of_name(name: str | None) -> str | None:
    """The class a KiCad-style entry name states (`R_0402…` → resistor),
    or None. Read past a `Library:` prefix."""
    if not name:
        return None
    bare = name.rsplit(":", 1)[-1]
    return next((cls for prefix, cls in _NAME_CLASS_PREFIXES if bare.startswith(prefix)), None)


def _class_compatible(entry: Entry, *, wanted: str | None, named: str | None) -> bool:
    """Whether an upload of class `wanted` (from its category) or, failing
    that, `named` (from its file name) may be answered by `entry`.

    Pads alone cannot tell a resistor 0402 from a capacitor 0402, and the
    owner's rule is that the two are never one footprint. So an upload
    whose category says nothing still may not fold into an entry whose
    classes or own name say another class. A category that names no class
    noun (`other:…`) holds resistors and capacitors alike, so there both
    KiCad names must state the same class."""
    if wanted is not None and not wanted.startswith(OTHER_PREFIX):
        return entry.classes == frozenset({wanted})
    if wanted is not None:
        # A root no class noun names: only the two KiCad names can tell.
        return (
            entry.classes == frozenset({wanted})
            and named is not None
            and class_of_name(entry.name) == named
        )
    if named is None:
        return True
    if entry.classes and entry.classes != frozenset({named}):
        return False
    return class_of_name(entry.name) in (None, named)


def category_class(db: Session, *, ws_id: UUID, category_id: UUID | None) -> str | None:
    """The class of one category, or None when it names nothing here."""
    if category_id is None:
        return None
    paths = category_name_paths(db, ws_id=ws_id, category_ids=[category_id])
    return class_of_path(paths.get(category_id))


def _category_is_polar(db: Session, ws_id: UUID, category_id: UUID | None) -> bool:
    if category_id is None:
        return False
    paths = category_name_paths(db, ws_id=ws_id, category_ids=[category_id])
    return polar_path(paths.get(category_id))


def _category_refs(db: Session, ws_id: UUID, kind: str) -> list[tuple[UUID, UUID | None]]:
    """(entry_id, category_id) for every place a category points at an entry."""
    model = MODELS[kind]
    fk = PART_FK[kind]
    rows: list[tuple[UUID, UUID | None]] = [
        (r[0], r[1])
        for r in db.execute(
            select(model.id, model.category_id)
            .where(model.workspace_id == ws_id)
            .where(model.archived_at.is_(None))
        )
    ]
    rows += [
        (r[0], r[1])
        for r in db.execute(
            select(fk, Part.category_id)
            .select_from(PartEda)
            .join(Part, and_(Part.id == PartEda.part_id, Part.workspace_id == ws_id))
            .where(PartEda.workspace_id == ws_id)
            .where(fk.is_not(None))
        )
    ]
    if kind == KIND_FOOTPRINT:
        rows += [
            (r[0], r[1])
            for r in db.execute(
                select(CategoryPackageFootprint.footprint_id, CategoryPackageFootprint.category_id)
                .where(CategoryPackageFootprint.workspace_id == ws_id)
            )
        ]
    else:
        rows += [
            (r[0], r[1])
            for r in db.execute(
                select(PartCategory.default_symbol_id, PartCategory.id)
                .where(PartCategory.workspace_id == ws_id)
                .where(PartCategory.archived_at.is_(None))
                .where(PartCategory.default_symbol_id.is_not(None))
            )
        ]
    return rows


def _classes(
    db: Session, ws_id: UUID, kind: str
) -> tuple[dict[UUID, frozenset[str]], set[UUID]]:
    """(entry -> classes, entries a polarised category points at)."""
    refs = _category_refs(db, ws_id, kind)
    paths = category_name_paths(db, ws_id=ws_id, category_ids=[c for _, c in refs])
    out: dict[UUID, set[str]] = defaultdict(set)
    polar: set[UUID] = set()
    for entry_id, category_id in refs:
        path = paths.get(category_id) if category_id else None
        cls = class_of_path(path)
        if cls:
            out[entry_id].add(cls)
        if polar_path(path):
            polar.add(entry_id)
    return {k: frozenset(v) for k, v in out.items()}, polar


def _part_counts(db: Session, ws_id: UUID, kind: str) -> dict[UUID, int]:
    fk = PART_FK[kind]
    counts: dict[UUID, int] = defaultdict(int)
    for (entry_id,) in db.execute(
        select(fk).where(PartEda.workspace_id == ws_id).where(fk.is_not(None))
    ):
        counts[entry_id] += 1
    return counts


def _datafile_shas_by_name(db: Session, ws_id: UUID) -> dict[str, set[str]]:
    out: dict[str, set[str]] = defaultdict(set)
    for name, sha in db.execute(
        select(EdaDatafile.name, EdaDatafile.sha256)
        .where(EdaDatafile.workspace_id == ws_id)
        .where(EdaDatafile.archived_at.is_(None))
        .where(EdaDatafile.kind.in_(_MODEL_FILE_KINDS))
    ):
        out[name].add(sha)
    return out


def _linked_shas(db: Session, ws_id: UUID) -> dict[UUID, set[str]]:
    out: dict[UUID, set[str]] = defaultdict(set)
    for footprint_id, sha in db.execute(
        select(EdaFootprintModel.footprint_id, EdaDatafile.sha256)
        .join(
            EdaDatafile,
            and_(
                EdaDatafile.id == EdaFootprintModel.datafile_id,
                EdaDatafile.workspace_id == ws_id,
            ),
        )
        .where(EdaFootprintModel.workspace_id == ws_id)
    ):
        out[footprint_id].add(sha)
    return out


def model_refs(
    paths: Iterable[str], *, linked: Iterable[str], by_name: dict[str, set[str]]
) -> frozenset[str]:
    """A footprint's 3D model reference: what the bytes name plus what is
    linked, hosted models by content."""
    paths = tuple(paths)
    refs = set(gs.external_model_refs(paths)) | {f"file:{s}" for s in linked}
    for name in gs.hosted_model_names(paths):
        shas = by_name.get(name)
        refs |= {f"file:{s}" for s in shas} if shas else {f"hosted:{model_stem(name)}"}
    return frozenset(refs)


def _loader(ws_id: UUID, kind: str, sha: str):
    ext = storage.EXT_BY_KIND[_STORAGE_KIND[kind]]
    path = storage.path_for(ws_id, f"{sha}.{ext}")

    def load() -> bytes:
        with open(path, "rb") as handle:
            return handle.read()

    return load


def signature_of(ws_id: UUID, kind: str, sha: str):
    """The cached signature of a stored file, or None when it has none."""
    try:
        if kind == KIND_FOOTPRINT:
            return gs.footprint_signature_cached(sha, _loader(ws_id, kind, sha))
        return gs.symbol_signature_cached(sha, _loader(ws_id, kind, sha))
    except (gs.NoSignature, OSError):
        return None


def load_entries(db: Session, *, ws_id: UUID, kind: str) -> list[Entry]:
    """Every ACTIVE entry of `kind` in the workspace that has a signature."""
    model = MODELS[kind]
    classes, polar = _classes(db, ws_id, kind)
    counts = _part_counts(db, ws_id, kind)
    linked = _linked_shas(db, ws_id) if kind == KIND_FOOTPRINT else {}
    by_name = _datafile_shas_by_name(db, ws_id) if kind == KIND_FOOTPRINT else {}
    entries: list[Entry] = []
    for row in db.execute(
        select(model)
        .where(model.workspace_id == ws_id)
        .where(model.archived_at.is_(None))
        .order_by(model.name.asc(), model.id.asc())
    ).scalars():
        sig = signature_of(ws_id, kind, row.sha256)
        if sig is None:
            continue
        models = (
            model_refs(sig.model_paths, linked=linked.get(row.id, ()), by_name=by_name)
            if kind == KIND_FOOTPRINT
            else frozenset()
        )
        entries.append(
            Entry(
                id=row.id,
                name=row.name,
                source=row.source,
                sha256=row.sha256,
                created_at=row.created_at,
                digest=sig.digest,
                models=models,
                classes=classes.get(row.id, frozenset()),
                parts=counts.get(row.id, 0),
                count=sig.pad_count if kind == KIND_FOOTPRINT else sig.pin_count,
                polar=row.id in polar,
            )
        )
    return entries


def keeper_order(entry: Entry) -> tuple:
    """Sort key: a `canonical` entry first, then the most used, then the
    oldest, then by name and id so the choice is deterministic."""
    created = entry.created_at.timestamp() if entry.created_at else 0.0
    return (entry.source != SOURCE_CANONICAL, -entry.parts, created, entry.name, str(entry.id))


def find_twin(
    db: Session,
    *,
    ws_id: UUID,
    kind: str,
    data: bytes,
    category_id: UUID | None = None,
    source: str = "manual",
    name: str | None = None,
) -> Entry | None:
    """An active entry an upload of `data` would duplicate, or None.

    Matches on signature + 3D model reference + class. The class is the
    upload's category's when it names one; otherwise the class its KiCad
    name states (`R_…`, `C_…`), which the twin must not contradict
    (`_class_compatible`); an upload with neither has no class to compare.
    A `canonical` upload only ever matches a `canonical` entry OF THE SAME
    NAME: the seed must be able to create the canonical copy beside a
    hand-uploaded twin, which `footprint-dedupe` then folds into it, and
    each canonical name is its own entry (`C` is never `C_Polarized`,
    `D` never `D_Zener`) even if a signature were ever to miss what tells
    them apart. Identical bytes under the SAME name are left to
    `service.upload_entry`'s own idempotent path; identical bytes under
    another name are a twin like any other.
    """
    try:
        sig = (
            gs.footprint_signature(data) if kind == KIND_FOOTPRINT else gs.symbol_signature(data)
        )
    except gs.NoSignature:
        return None
    models: frozenset[str] = frozenset()
    if kind == KIND_FOOTPRINT:
        models = model_refs(
            sig.model_paths, linked=(), by_name=_datafile_shas_by_name(db, ws_id)
        )
    if kind == KIND_FOOTPRINT and sig.pad_count == TWO_TERMINAL and (
        polar_name(name) or _category_is_polar(db, ws_id, category_id)
    ):
        # Same copper, but which pad the silkscreen marks as cathode / +
        # is not compared: never answer a polarised upload with a twin.
        return None
    wanted = category_class(db, ws_id=ws_id, category_id=category_id)
    named = class_of_name(name)
    sha, _ = storage.digest(data)
    matches = [
        e
        for e in load_entries(db, ws_id=ws_id, kind=kind)
        if e.digest == sig.digest
        and e.models == models
        and not (e.sha256 == sha and e.name == name)
        and _class_compatible(e, wanted=wanted, named=named)
        and (source != SOURCE_CANONICAL or (e.source == SOURCE_CANONICAL and e.name == name))
    ]
    return min(matches, key=keeper_order) if matches else None


def existing_twin(
    db: Session,
    *,
    ws,
    kind: str,
    data: bytes,
    category_id: UUID | None = None,
    source: str = "manual",
    name: str | None = None,
    class_hint_category_id: UUID | None = None,
):
    """The upload-path wrapper: the twin's ORM row, or None.

    The category is validated FIRST, as `upload_entry` does, so a foreign
    or unknown `category_id` is a 404 on this path too rather than a
    silently unfiltered match.

    `class_hint_category_id` is a category used ONLY to class the upload
    (the part's own, on the MCP path): it is not being assigned, so it is
    not validated — a part may sit in an archived category — and
    `find_twin` reads it workspace-scoped like any other.
    """
    from app.domain.eda.service import assert_category

    assert_category(db, ws=ws, category_id=category_id, changed=True)
    twin = find_twin(
        db, ws_id=ws.id, kind=kind, data=data,
        category_id=category_id if category_id is not None else class_hint_category_id,
        source=source, name=name,
    )
    return db.get(MODELS[kind], twin.id) if twin is not None else None
