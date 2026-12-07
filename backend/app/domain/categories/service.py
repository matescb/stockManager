"""Part-category CRUD.

Every function is workspace-scoped: reads filter on `ws.id`, lookups go
through `assert_in_workspace` so a foreign UUID is a 404 rather than a
cross-tenant read (ADR-0002). Writes `db.flush()` — the `get_db`
dependency owns the commit.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Iterable
from uuid import UUID

from fastapi import HTTPException, status
from sqlalchemy import Select, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api._helpers import assert_in_workspace
from app.core.errors import ErrorCodes, raise_http
from app.core.time import utcnow
from app.domain.categories.cad import assert_default_symbol
from app.domain.categories.models import PartCategory
from app.domain.categories.schemas import PartCategoryIn, PartCategoryPatch
from app.domain.categories.tree import (
    lock_workspace_tree,
    tree_paths,
    validate_parent,
)

UQ_PART_CATEGORIES_WS_NAME = "uq_part_categories_ws_name"
UQ_PART_CATEGORIES_WS_SLUG = "uq_part_categories_ws_slug"

# `library_slug` is String(60) — truncate before the trailing-dash strip so
# a cut mid-word can't leave the slug ending in a separator.
_SLUG_MAX_LENGTH = 60
_SLUG_FALLBACK = "category"
_NON_SLUG_RUN = re.compile(r"[^a-z0-9]+")

# Columns a PATCH may not blank out — they're NOT NULL in the schema, so a
# `null` for one of them means "leave alone", not "clear".
_NON_NULLABLE_PATCH_FIELDS = frozenset({"name", "sort_order", "library_slug"})


def slugify(value: str) -> str:
    """Derive a URL- and KiCad-library-safe slug from free text.

    Lower-cases, collapses every run of non-alphanumerics to one dash,
    trims dashes off both ends, and truncates to the column width.
    Returns `"category"` when nothing usable survives (e.g. a name made
    entirely of punctuation or non-Latin script).
    """
    slug = _NON_SLUG_RUN.sub("-", value.strip().lower()).strip("-")
    return slug[:_SLUG_MAX_LENGTH].strip("-") or _SLUG_FALLBACK


def _active_by(
    db: Session,
    *,
    ws: Any,
    column,
    value: str,
    exclude_id: UUID | None = None,
) -> PartCategory | None:
    stmt: Select = (
        select(PartCategory)
        .where(PartCategory.workspace_id == ws.id)
        .where(PartCategory.archived_at.is_(None))
        .where(column == value)
    )
    if exclude_id is not None:
        stmt = stmt.where(PartCategory.id != exclude_id)
    return db.execute(stmt.limit(1)).scalars().first()


def _raise_conflict(existing: PartCategory, *, code: str, message: str) -> None:
    raise_http(
        status.HTTP_409_CONFLICT,
        code=code,
        message=message,
        existing_id=str(existing.id),
        existing_name=existing.name,
    )


def _assert_available(
    db: Session,
    *,
    ws: Any,
    name: str,
    library_slug: str,
    exclude_id: UUID | None = None,
) -> None:
    """Pre-flight the two partial unique indexes so the caller gets a 409
    naming the row it collided with, instead of a bare IntegrityError."""
    clash = _active_by(
        db, ws=ws, column=PartCategory.name, value=name, exclude_id=exclude_id
    )
    if clash is not None:
        _raise_conflict(
            clash,
            code=ErrorCodes.CATEGORY_NAME_CONFLICT,
            message=f'category "{name}" already exists',
        )
    clash = _active_by(
        db, ws=ws, column=PartCategory.library_slug, value=library_slug, exclude_id=exclude_id
    )
    if clash is not None:
        _raise_conflict(
            clash,
            code=ErrorCodes.CATEGORY_SLUG_CONFLICT,
            message=f'library slug "{library_slug}" is already used by "{clash.name}"',
        )


def _raise_for_unique_violation(exc: IntegrityError, *, name: str, library_slug: str) -> None:
    """Map a lost race on either partial unique index onto the same 409 the
    pre-check would have produced. Two concurrent creates both pass
    `_assert_available` and only one reaches COMMIT; without this the loser
    gets a 500."""
    diag = getattr(getattr(exc, "orig", None), "diag", None)
    constraint = getattr(diag, "constraint_name", None)
    if constraint == UQ_PART_CATEGORIES_WS_NAME:
        raise_http(
            status.HTTP_409_CONFLICT,
            code=ErrorCodes.CATEGORY_NAME_CONFLICT,
            message=f'category "{name}" already exists',
        )
    if constraint == UQ_PART_CATEGORIES_WS_SLUG:
        raise_http(
            status.HTTP_409_CONFLICT,
            code=ErrorCodes.CATEGORY_SLUG_CONFLICT,
            message=f'library slug "{library_slug}" is already in use',
        )


def list_categories(
    db: Session,
    *,
    ws: Any,
    include_archived: bool = False,
    limit: int = 200,
) -> list[PartCategory]:
    stmt = select(PartCategory).where(PartCategory.workspace_id == ws.id)
    if not include_archived:
        stmt = stmt.where(PartCategory.archived_at.is_(None))
    stmt = stmt.order_by(PartCategory.sort_order.asc(), PartCategory.name.asc())
    stmt = stmt.limit(limit)
    return list(db.execute(stmt).scalars())


def get_category(db: Session, *, ws: Any, category_id: UUID) -> PartCategory:
    """Fetch one category, archived included (so the restore path still
    resolves). 404 on miss *or* cross-workspace — re-coded to the
    domain-specific `category.not_found` the way `_parts_shared.get_part`
    does, so the frontend can switch on it."""
    try:
        return assert_in_workspace(db, PartCategory, category_id, ws.id, label="category")
    except HTTPException as exc:
        # Only re-code the 404; if assert_in_workspace ever grows another
        # status (403/400), let it through untouched instead of silently
        # rewriting it into a not-found.
        if exc.status_code != status.HTTP_404_NOT_FOUND:
            raise
        raise_http(
            status.HTTP_404_NOT_FOUND,
            code=ErrorCodes.CATEGORY_NOT_FOUND,
            message="category not found",
        )


def create_category(
    db: Session,
    *,
    ws: Any,
    user_id: UUID | None,
    payload: PartCategoryIn,
) -> PartCategory:
    library_slug = payload.library_slug or slugify(payload.name)
    _assert_available(db, ws=ws, name=payload.name, library_slug=library_slug)
    # A create lands a leaf, so only the parent's own depth is at stake —
    # but the parent still has to exist, in this workspace, unarchived.
    validate_parent(db, ws=ws, parent_id=payload.parent_id)
    assert_default_symbol(db, ws=ws, symbol_id=payload.default_symbol_id, changed=True)

    category = PartCategory(
        workspace_id=ws.id,
        name=payload.name,
        description=payload.description,
        sort_order=payload.sort_order,
        refdes_prefix=payload.refdes_prefix,
        default_symbol_ref=payload.default_symbol_ref,
        default_footprint_ref=payload.default_footprint_ref,
        default_symbol_id=payload.default_symbol_id,
        footprint_filters=payload.footprint_filters,
        value_template=payload.value_template,
        kicad_fields=payload.kicad_fields,
        list_columns=payload.list_columns,
        # JSONB wants a plain dict, not the Pydantic record — `psycopg`
        # would refuse the model. `update_category` gets this for free from
        # `model_dump`, which recurses; a direct field read does not.
        list_sort=payload.list_sort.model_dump() if payload.list_sort else None,
        library_slug=library_slug,
        parent_id=payload.parent_id,
        created_by=user_id,
        updated_by=user_id,
    )
    try:
        with db.begin_nested():
            db.add(category)
            db.flush()
    except IntegrityError as exc:
        _raise_for_unique_violation(exc, name=payload.name, library_slug=library_slug)
        raise
    return category


def update_category(
    db: Session,
    *,
    ws: Any,
    category_id: UUID,
    user_id: UUID | None,
    payload: PartCategoryPatch,
) -> PartCategory:
    category = get_category(db, ws=ws, category_id=category_id)
    data = payload.model_dump(exclude_unset=True)
    # These columns are NOT NULL, so an explicit null can't mean anything —
    # reject it honestly instead of silently dropping it (a silent no-op
    # would return 200 while ignoring what the caller asked for).
    for field in _NON_NULLABLE_PATCH_FIELDS:
        if field in data and data[field] is None:
            raise_http(
                status.HTTP_422_UNPROCESSABLE_ENTITY,
                code=ErrorCodes.CATEGORY_FIELD_NOT_NULLABLE,
                message=f"{field} cannot be null",
            )

    # Renaming deliberately does NOT re-derive `library_slug`: it's the
    # stable identifier a KiCad library nickname is built from, so it only
    # moves when the caller asks for it explicitly.
    name = data.get("name", category.name)
    library_slug = data.get("library_slug", category.library_slug)
    if category.archived_at is None:
        _assert_available(
            db, ws=ws, name=name, library_slug=library_slug, exclude_id=category.id
        )

    # Reparenting: `parent_id` present-and-null is a real request ("move to
    # the root"), which is why this reads `data` rather than
    # `data.get(...) is not None`. `validate_parent` no-ops on None.
    if "parent_id" in data:
        validate_parent(
            db, ws=ws, parent_id=data["parent_id"], category_id=category.id
        )

    if "default_symbol_id" in data:
        assert_default_symbol(
            db,
            ws=ws,
            symbol_id=data["default_symbol_id"],
            changed=data["default_symbol_id"] != category.default_symbol_id,
        )

    for key, value in data.items():
        setattr(category, key, value)
    category.updated_by = user_id
    try:
        with db.begin_nested():
            db.flush()
    except IntegrityError as exc:
        _raise_for_unique_violation(exc, name=name, library_slug=library_slug)
        raise
    return category


def archive_category(
    db: Session,
    *,
    ws: Any,
    category_id: UUID,
    user_id: UUID | None,
) -> tuple[PartCategory, int]:
    """Archive a category and promote its direct children to root.

    Returns `(category, promoted_children)`.

    **Why promote.** The FK is `ON DELETE SET NULL` (alembic 0078), so a
    hard delete already promotes orphans to the root rather than cascading
    the subtree away. Archive is the only delete the UI offers, and it does
    not fire that FK action — so without this the two paths would disagree,
    and the active tree would contain children whose parent is not in it.
    Every renderer would then have to invent its own answer for "parent not
    found" (the frontend's `buildCategoryTree` treats it as a root, which
    is the same answer — but agreeing by coincidence is not a contract).
    Doing it here makes the stored data match what is drawn, and makes the
    confirm dialog's promise ("its subcategories move up to the top level")
    literally true.

    Children are promoted whether or not they are themselves archived: an
    archived child that is later restored must not come back pointing at an
    archived parent.
    """
    category = get_category(db, ws=ws, category_id=category_id)
    if category.archived_at is not None:
        return category, 0

    # Same lock the reparent path takes, for the same reason: this changes
    # the tree's shape, and a concurrent reparent moving a child *onto* this
    # category would otherwise slip in between the promoting UPDATE and the
    # archive, leaving an active child under an archived parent.
    lock_workspace_tree(db, workspace_id=ws.id)

    promoted = db.execute(
        update(PartCategory)
        .where(PartCategory.workspace_id == ws.id)
        .where(PartCategory.parent_id == category.id)
        .values(parent_id=None, updated_by=user_id)
    ).rowcount

    category.archived_at = utcnow()
    category.updated_by = user_id
    db.flush()
    # rowcount is -1 on drivers that don't report it; clamp so the audit
    # comment never claims a negative promotion.
    return category, max(promoted, 0)


def restore_category(
    db: Session,
    *,
    ws: Any,
    category_id: UUID,
    user_id: UUID | None,
) -> PartCategory:
    """Un-archive. The name and slug were freed on archive, so another row
    may have taken them in the meantime — that's a 409, not a silent
    IntegrityError at commit time."""
    category = get_category(db, ws=ws, category_id=category_id)
    if category.archived_at is None:
        return category
    _assert_available(
        db,
        ws=ws,
        name=category.name,
        library_slug=category.library_slug,
        exclude_id=category.id,
    )
    category.archived_at = None
    category.updated_by = user_id
    try:
        with db.begin_nested():
            db.flush()
    except IntegrityError as exc:
        _raise_for_unique_violation(
            exc, name=category.name, library_slug=category.library_slug
        )
        raise
    return category


# ---------------------------------------------------------------------------
# Name paths — "Capacitors / Ceramic" <-> a row of this workspace's tree.
#
# Provider import (A4) decides a category as a NAME PATH, because the rule
# table is shared by every workspace and ids are not. The functions below
# are the only translation between the two, and none of them writes: a
# workspace's tree is curated, and a vendor taxonomy we do not control
# must never grow it. A path that names nothing leaves the part
# uncategorized and comes back as a suggestion instead.
#
# All of it runs off ONE query, held in a `CategoryIndex`. That matters
# because the callers are loops: bulk-import-from-scan resolves a path
# and a slug for up to 50 parts in one request, and the parts list needs
# a path per row. Building the index per call made that ~100 full scans
# of `part_categories`; building it once per request makes it one.
#
# Everything walks in Python for the reason `tree.py` gives at length: a
# category tree is a few hundred rows of two columns, and a dict lookup
# per level beats a recursive CTE nobody here can review.
# ---------------------------------------------------------------------------

PATH_SEPARATOR = " / "
_PATH_SPLIT = "/"


@dataclass(frozen=True)
class CategoryIndex:
    """One workspace's tree, loaded once and answered from memory.

    `active_children` holds only unarchived rows, because filing a new
    part into an archived category would be invisible — it is hidden from
    every picker. `paths` covers EVERY row including archived ones,
    because a part can still point at one and should keep the schema its
    category implies rather than silently dropping to the common keys.
    """

    #: Every row, archived included, by id.
    rows_by_id: dict[UUID, PartCategory]
    #: Active rows only, grouped by `parent_id`, in listing order.
    active_children: dict[UUID | None, list[PartCategory]]
    #: Every row's ` / `-joined name path.
    paths: dict[UUID, str]


def category_index(db: Session, *, ws_id: UUID) -> CategoryIndex:
    """Load one workspace's categories and pre-compute both lookups.

    Workspace-scoped like every other read in this domain — the index is
    the only thing the walks below can see, so a row from another
    workspace can never be reached (CLAUDE.md: isolation is enforced in
    code, not the DB).
    """
    rows = list(
        db.execute(
            select(PartCategory)
            .where(PartCategory.workspace_id == ws_id)
            .order_by(
                PartCategory.sort_order.asc(),
                PartCategory.name.asc(),
                PartCategory.id.asc(),
            )
        ).scalars()
    )
    active_children: dict[UUID | None, list[PartCategory]] = {}
    for row in rows:
        if row.archived_at is None:
            active_children.setdefault(row.parent_id, []).append(row)
    # `tree.py::tree_paths` already knows how to turn an adjacency list
    # into per-row path names — the KiCad category document is built from
    # it (#921). Reused rather than re-walked so the two consumers cannot
    # disagree about what "Capacitors / Ceramic" means.
    paths = {row.id: path for row, path in tree_paths(rows, separator=PATH_SEPARATOR)}
    return CategoryIndex(
        rows_by_id={row.id: row for row in rows},
        active_children=active_children,
        paths=paths,
    )


def _index(db: Session, ws_id: UUID, index: CategoryIndex | None) -> CategoryIndex:
    return index if index is not None else category_index(db, ws_id=ws_id)


def split_category_path(path: str | None) -> list[str]:
    """`"Capacitors / Ceramic"` -> `["Capacitors", "Ceramic"]`; junk -> `[]`."""
    if not path:
        return []
    return [segment.strip() for segment in path.split(_PATH_SPLIT) if segment.strip()]


def resolve_category_path(
    db: Session,
    *,
    ws_id: UUID,
    path: str | None,
    index: CategoryIndex | None = None,
) -> PartCategory | None:
    """The active category one name path names, or ``None``.

    Each segment is matched case-insensitively against the *children of
    the previous segment*, so "Capacitors / Ceramic" does not match a
    root-level "Ceramic" — the path is a claim about the shape of the
    tree, not a name search. Archived rows never match.

    Case-insensitive uniqueness is deliberately not enforced on
    `part_categories` (see `models.py`), so two siblings can differ only
    in case. An exact-case match wins; otherwise the first in
    `(sort_order, name, id)` order does, which is the order every other
    category listing uses.
    """
    segments = split_category_path(path)
    if not segments:
        return None
    return _walk(_index(db, ws_id, index).active_children, segments)


def resolve_category_path_or_root(
    db: Session,
    *,
    ws_id: UUID,
    path: str | None,
    index: CategoryIndex | None = None,
) -> PartCategory | None:
    """`resolve_category_path`, falling back to the path's first segment.

    The sub-category seed (A6) has not run anywhere, so
    "Capacitors / Ceramic" exists on no workspace yet while "Capacitors"
    exists on most. Filing the part one level up is strictly better than
    leaving it uncategorized — the root still carries a KiCad refdes
    prefix and still groups the part. Returns ``None`` when even the root
    is absent.
    """
    segments = split_category_path(path)
    if not segments:
        return None
    children = _index(db, ws_id, index).active_children
    return _walk(children, segments) or (
        _walk(children, segments[:1]) if len(segments) > 1 else None
    )


def category_name_path(
    db: Session,
    *,
    ws_id: UUID,
    category_id: UUID | None,
    index: CategoryIndex | None = None,
) -> str | None:
    """The reverse: a category id -> `"Capacitors / Ceramic"`.

    Feeds `spec_schema.category_slug_for`, which is how a part's category
    picks its spec schema. ``None`` for an unknown id and for an id in
    another workspace.
    """
    if category_id is None:
        return None
    return _index(db, ws_id, index).paths.get(category_id)


def category_name_paths(
    db: Session,
    *,
    ws_id: UUID,
    category_ids: Iterable[UUID | None],
    index: CategoryIndex | None = None,
) -> dict[UUID, str]:
    """`category_name_path` for a whole page, off one query.

    Ids that name nothing in this workspace are simply absent from the
    result.
    """
    wanted = {cid for cid in category_ids if cid is not None}
    if not wanted:
        return {}
    paths = _index(db, ws_id, index).paths
    return {cid: paths[cid] for cid in wanted if cid in paths}


def _walk(
    children: dict[UUID | None, list[PartCategory]], segments: list[str]
) -> PartCategory | None:
    parent_id: UUID | None = None
    node: PartCategory | None = None
    for segment in segments:
        node = _match(children.get(parent_id, ()), segment)
        if node is None:
            return None
        parent_id = node.id
    return node


def _match(siblings, segment: str) -> PartCategory | None:
    wanted = segment.casefold()
    fallback: PartCategory | None = None
    for row in siblings:
        if row.name == segment:
            return row
        if fallback is None and row.name.casefold() == wanted:
            fallback = row
    return fallback
