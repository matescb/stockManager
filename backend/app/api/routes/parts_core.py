"""Core parts CRUD, stock/lots roll-up, substitutes, meta-members, activity.

All endpoints in this module share the /api/parts prefix (registered in
main.py). No URL structure changes from the original monolithic parts.py.
"""
from __future__ import annotations

import logging
import re
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request, status
from sqlalchemy import or_, select

from app.api._helpers import assert_in_workspace, require_resource_access
from app.api.routes._activity import (
    _DEFAULT_LIMIT,
    _MAX_LIMIT,
    route_activity,
)
from app.api.routes._parts_shared import (
    audit_fields_comment as _audit_fields_comment,
)
from app.api.routes._parts_shared import (
    curated_specs_for_parts,
    package_specs_for_parts,
)
from app.api.routes._parts_shared import (
    get_part as _get_part,
)
from app.api.routes._parts_shared import (
    image_urls_for_parts as _image_urls_for_parts,
)
from app.api.routes._parts_shared import (
    missing_specs_for_parts as _missing_specs_for_parts,
)
from app.api.routes._parts_shared import (
    provider_links_for as _provider_links_for,
)
from app.api.routes._parts_shared import (
    serialize_part as _serialize,
)
from app.api.routes._parts_shared import (
    serialize_part_rows as _serialize_rows,
)
from app.core.deps import CurrentUser, CurrentWorkspace, DbSession, require_role
from app.core.errors import ErrorCodes, raise_http
from app.core.pagination import decode_cursor, paginate
from app.core.ratelimit import limiter, workspace_key
from app.core.responses import Envelope, ok
from app.core.time import utcnow
from app.domain._quantity import quantity_out
from app.domain.audit.service import log as _audit_log
from app.domain.categories import tree as category_tree
from app.domain.categories.models import PartCategory
from app.domain.categories.service import category_index as _category_index
from app.domain.custom_fields.models import CustomField
from app.domain.parts import lifecycle_compliance
from app.domain.parts.models import Part
from app.domain.parts.naming import alias_matches
from app.domain.parts.part_type import sync_part_type_and_log
from app.domain.parts.provider_links import (
    delete_link as _delete_provider_link,
)
from app.domain.parts.provider_links import (
    get_link as _get_provider_link,
)
from app.domain.parts.schemas import (
    BulkDeleteIn,
    PartIn,
    PartPatch,
)
from app.domain.parts.services import spec_columns as _spec_columns
from app.domain.parts.services.create_part import (
    create_part as _create_part,
)
from app.domain.parts.services.documents import list_part_documents
from app.domain.parts.services.part_name_policy import (
    apply_generated_name,
    is_parametric_category,
    refuse_role_name,
)
from app.domain.parts.services.stored_prices import stored_prices_for_parts
from app.domain.stock.models import StockEntry
from app.domain.stock.service import (
    reserved_quantity,
    stock_summary_for_part,
    total_for_part,
)
from app.domain.storage.models import StorageLocation

router = APIRouter()
logger = logging.getLogger(__name__)


@router.get("")
def list_parts(
    db: DbSession,
    ws: CurrentWorkspace,
    q: str | None = Query(default=None),
    archived: bool = Query(default=False),
    mpn: str | None = Query(default=None),
    category_id: UUID | None = Query(default=None),
    include_descendants: bool = Query(default=True),
    spec_columns: str | None = Query(default=None),
    sort: str | None = Query(default=None),
    dir: str = Query(default="asc", pattern="^(asc|desc)$"),
    limit: int = Query(default=50, le=200),
    cursor: str | None = Query(default=None),
    paged: bool = Query(default=False),
) -> Envelope[object]:
    """List parts.

    Two response shapes — keyed off the request, NOT the route:

      - Default (no ``cursor``, no ``paged=true``): bare list of parts,
        respecting ``limit`` (default 50, max 200). Preserves the
        pre-cursor public API so the many lookup-style consumers (BOM
        dropdowns, OrderDetail, ScanImport's MPN dup check, …) keep
        working without per-call migration. Callers that need more than
        the default 50 must pass ``?limit=N`` explicitly (capped at 200).
        For workspaces larger than 200 parts use the cursor-paged path.

      - Cursor opt-in (``?cursor=…`` OR ``?paged=true``): paged envelope
        ``{items: [...], next_cursor: str | null}``.
        Pass ``?cursor=<next_cursor>`` from the previous response to fetch
        the next page.  ``next_cursor`` is null when no further pages
        exist. The ``cursor`` is an HMAC-signed blob — tampering returns
        400.

    ``category_id`` filters to one category and, by default
    (``include_descendants=true``), everything nested beneath it — clicking
    a branch node and seeing nothing because every part is filed on a leaf
    is what makes a tree feel broken. See ``docs/api/parts.md``.

    ``spec_columns`` / ``sort=spec:<key>`` / ``dir`` add and order the
    category's per-category spec columns. All three need ``category_id``
    — the legal key vocabulary IS the category's — and are ignored
    without it. Validation, the batched value fetch and the JOINed sort
    live in ``domain/parts/services/spec_columns.py``.

    Every row carries ``lifecycle`` and ``compliance`` in the MCP
    ``get_part`` shape (SM-004), loaded for the whole page in two batched
    statements by ``lifecycle_compliance.for_parts`` — no flag, so an
    MPN lookup (``?mpn=``) answers lifecycle without a second request.

    Every query is scoped to the current workspace (CLAUDE.md invariant).
    """
    use_paged = paged or cursor is not None
    decoded_cursor = decode_cursor(cursor) if cursor else None
    # ONE load of this workspace's category tree, shared by the three
    # things that need it: expanding the filter to its descendants,
    # resolving the category's spec schema, and the completeness badge.
    # Loading it per question was four statements where two used to do.
    index = _category_index(db, ws_id=ws.id) if category_id is not None else None
    spec = _spec_columns.resolve_request(
        db, ws=ws, category_id=category_id, columns=spec_columns,
        sort=sort, direction=dir, include_descendants=include_descendants,
        index=index,
    )

    stmt = select(Part).where(Part.workspace_id == ws.id)
    stmt = stmt.where(Part.archived_at.is_(None) if not archived else Part.archived_at.is_not(None))
    if mpn:
        stmt = stmt.where(Part.mpn == mpn)
    if q:
        like = f"%{q}%"
        stmt = stmt.where(
            or_(
                Part.name.ilike(like),
                Part.mpn.ilike(like),
                Part.manufacturer.ilike(like),
                Part.internal_part_number.ilike(like),
                Part.description.ilike(like),
                alias_matches(ws.id, like),
            )
        )

    # MUST go on `stmt`, BEFORE paginate(): the cursor is an HMAC-signed
    # seek position over whatever `stmt` selects, so filtering the returned
    # page instead yields short and empty pages. Full argument and the
    # workspace 404 live in `category_filter_ids`.
    if category_id is not None:
        stmt = stmt.where(Part.category_id.in_(category_tree.category_filter_ids(
            db, ws=ws, category_id=category_id,
            include_descendants=include_descendants, index=index,
        )))

    if spec.sort is not None:
        # Ordering by a spec JOINs `custom_fields` and seeks on
        # `(value_num, value, id)`. The page shape is unchanged.
        parts, next_cursor = _spec_columns.sorted_page(
            db, stmt, ws_id=ws.id, sort=spec.sort,
            cursor=decoded_cursor, limit=limit, scope=spec.cursor_scope,
        )
    elif use_paged:
        parts, next_cursor = paginate(
            db,
            stmt,
            sort_col=Part.name,
            id_col=Part.id,
            cursor=decoded_cursor,
            limit=limit,
        )
    else:
        # Legacy bare-list shape — keep the same ORDER BY (name, id) the
        # paged path uses so two consumers viewing the same workspace in
        # the same instant agree on row order. ``limit`` is honoured here
        # too (issue #286) — previously it was silently ignored on this
        # branch and a workspace with 50k parts would ship the entire
        # catalog over the wire.
        parts = list(
            db.execute(
                stmt.order_by(Part.name.asc(), Part.id.asc()).limit(limit)
            ).scalars()
        )
        next_cursor = None

    # One batched query per extra, for the whole page — see
    # `_parts_shared.serialize_part_rows`.
    items = _serialize_rows(
        db, ws_id=ws.id, parts=parts, spec_keys=spec.columns, index=index, ws=ws
    )
    if use_paged:
        return ok({"items": items, "next_cursor": next_cursor})
    return ok(items)


@router.post("", status_code=status.HTTP_201_CREATED)
def create_part(
    request: Request,
    payload: PartIn,
    db: DbSession,
    ws: CurrentWorkspace,
    user: CurrentUser,
) -> Envelope[dict]:
    """Create a part.

    Every rule — name defaults to MPN, at least one of the two, the 409
    naming the MPN's existing owner, the workspace checks on the
    caller-supplied category and storage FKs — lives in
    `domain/parts/services/create_part.py`, because the MCP
    `create_part` tool has to apply exactly the same ones. Audit and
    serialisation stay here: `get_db` commits on clean route exit
    (BE2-010), so there is no route-local commit either.
    """
    created = _create_part(db, ws=ws, user_id=user.id, payload=payload)
    p = created.part
    _audit_log(
        db,
        ws=ws,
        user=user,
        action="part.created",
        target_type="part",
        target_ids=[p.id],
        comment=_audit_fields_comment(set(payload.model_fields_set) | {"name"}),
        request_id=getattr(request.state, "request_id", None),
    )
    return ok({
        **_serialize(p, on_hand=0, reserved=0),
        # Parametric category: the supplied name was replaced by the
        # generated one (`part_name_policy.py`).
        "name_generated": created.name_generated,
    })


@router.get("/{part_id}")
def get_part(part_id: UUID, db: DbSession, ws: CurrentWorkspace):
    # Read endpoint — the archived part page still loads (so the user
    # can read it, restore it, or check past activity).
    p = _get_part(db, ws.id, part_id, include_archived=True)
    on_hand = total_for_part(db, workspace_id=ws.id, part_id=p.id)
    reserved = reserved_quantity(db, workspace_id=ws.id, part_id=p.id)
    image_url = _image_urls_for_parts(db, ws.id, [p.id]).get(p.id)
    return ok(
        _serialize(
            p,
            on_hand=on_hand,
            reserved=reserved,
            image_url=image_url,
            provider_links=_provider_links_for(db, ws.id, p.id),
            missing_specs=_missing_specs_for_parts(db, ws.id, [p]).get(p.id, []),
            # Same helper, same dict as MCP `get_part` (SM-004): netsch
            # reads parts over REST and must see what an agent sees.
            lifecycle=lifecycle_compliance.for_parts(db, ws, [p.id])[p.id],
            # edaflow SM-016: netsch compares the case size with the footprint.
            package_spec=package_specs_for_parts(db, ws.id, [p.id])[p.id],
            # edaflow SM-017: stored price ladders, no provider call.
            prices=stored_prices_for_parts(db, ws.id, [p.id])[p.id],
            # edaflow SM-018: value, tolerance, dielectric, voltage for passives.
            curated_specs=curated_specs_for_parts(db, ws.id, [p.id])[p.id],
            # edaflow SM-020: stored PDFs, as MCP `list_part_documents`.
            # Reading never fetches; the hourly cron does the downloads.
            documents=list_part_documents(db, ws=ws, part=p),
        )
    )


@router.patch("/{part_id}")
def patch_part(
    request: Request,
    part_id: UUID,
    payload: PartPatch,
    db: DbSession,
    ws: CurrentWorkspace,
    user: CurrentUser,
):
    # Write — refuse archived parts. Editing a retired part would create
    # a misleading audit trail and is the BE2-016 vector.
    p = _get_part(db, ws.id, part_id)
    data = payload.model_dump(exclude_unset=True)
    unlink = bool(data.pop("unlink_provider", False))

    # Linked-part guards: manufacturer + MPN are provider-owned for as long
    # as the link is active. The user must explicitly unlink to edit them.
    if p.linked_provider and not unlink:
        for f in ("manufacturer", "mpn"):
            if f in data and data[f] != getattr(p, f):
                raise_http(
                    400,
                    code=ErrorCodes.PART_LINKED_PROVIDER_OWNED_FIELD,
                    message=(
                        f"{f} is provider-owned on a linked part; "
                        "pass unlink_provider=true to take ownership"
                    ),
                    field=f,
                )

    # Editing description on a linked part flips the locally-edited flag so
    # subsequent provider refreshes won't overwrite the user's wording.
    if (
        "description" in data
        and p.linked_provider is not None
        and data["description"] != p.description
    ):
        p.description_locally_edited = True

    # default_storage_location_id is caller-supplied via the generic setattr
    # loop below; must validate it before assignment. None clears the FK,
    # which is allowed without lookup.
    if data.get("default_storage_location_id") is not None:
        assert_in_workspace(
            db, StorageLocation, data["default_storage_location_id"], ws.id,
            label="storage location",
        )

    # Same as above — an explicit null clears the category and needs no
    # lookup; a UUID must resolve inside this workspace. Archived is only
    # rejected when the value CHANGES: a part already pointing at a
    # since-archived category must stay patchable (the settings form
    # round-trips the current value).
    if data.get("category_id") is not None:
        category = assert_in_workspace(
            db, PartCategory, data["category_id"], ws.id, label="category"
        )
        if category.archived_at is not None and data["category_id"] != p.category_id:
            raise_http(409, ErrorCodes.CATEGORY_ARCHIVED, "Category is archived")

    # Only a CHANGED name is checked, so a part named before the rule
    # (prod has 53 named by role) stays patchable for everything else.
    name_changed = "name" in data and data["name"] != p.name
    parametric = name_changed and is_parametric_category(
        db, workspace_id=ws.id, category_id=data.get("category_id", p.category_id)
    )
    if name_changed and not parametric:
        refuse_role_name(data["name"], data.get("mpn", p.mpn))

    for k, v in data.items():
        setattr(p, k, v)
    p.updated_by = user.id

    name_generated = False
    if parametric:
        name_generated = apply_generated_name(db, workspace_id=ws.id, part=p)
        if not name_generated:
            # No MPN and specs too thin to render: the supplied name stays.
            refuse_role_name(p.name, p.mpn)

    if unlink:
        # The link row for the provider being released has to go with it,
        # or the part keeps advertising a link whose part columns are now
        # locally owned. Secondary links are untouched.
        if p.linked_provider:
            primary_link = _get_provider_link(
                db, workspace_id=ws.id, part_id=p.id, provider=p.linked_provider
            )
            if primary_link is not None:
                _delete_provider_link(db, primary_link)
        p.linked_provider = None
        p.last_refresh_at = None
        p.description_locally_edited = False
        # Convert every provider/override custom_field on this part into a
        # plain manual row, dropping the saved original.
        rows = list(
            db.execute(
                select(CustomField)
                .where(CustomField.workspace_id == ws.id)
                .where(CustomField.object_type == "part")
                .where(CustomField.object_id == p.id)
                .where(CustomField.source.in_(["provider", "override"]))
                # Retired junk stays retired. Promoting an archived row to
                # `manual` would leave an invisible row holding its
                # `uq_cf_unique` slot for good (A3 / ADR-0034).
                .where(CustomField.archived_at.is_(None))
            ).scalars()
        )
        for r in rows:
            r.source = "manual"
            r.original_value = None
            # The row is the user's now; a later refresh must not read the
            # stamp and treat it as the provider's own.
            r.provider = None
            r.updated_by = user.id
        # Releasing the link makes the part locally owned — the type has
        # to follow, or the pill keeps claiming a provider backs it.
        request_id = getattr(request.state, "request_id", None)
        sync_part_type_and_log(db, ws=ws, user=user, part=p, request_id=request_id)

    _audit_log(
        db,
        ws=ws,
        user=user,
        action="part.updated",
        target_type="part",
        target_ids=[p.id],
        comment=_audit_fields_comment(set(payload.model_fields_set)),
        request_id=getattr(request.state, "request_id", None),
    )
    return ok({
        **_serialize(
            p,
            on_hand=total_for_part(db, workspace_id=ws.id, part_id=p.id),
            reserved=reserved_quantity(db, workspace_id=ws.id, part_id=p.id),
            provider_links=_provider_links_for(db, ws.id, p.id),
        ),
        "name_generated": name_generated,
    })


# Archive/restore are admin+ — they're workspace-management ops, not
# regular operational tasks. Members get a 403 if they try (Arch HIGH-3).
# `require_resource_access` enforces resource-existence BEFORE the role
# check, so a non-admin probing a foreign workspace's part_id gets 404
# (not 403). The previous shape used `Depends(require_role("admin"))`
# which fired the role check first and turned the response into a
# membership oracle (BE2-009).
@router.post("/{part_id}/archive")
def archive_part(
    request: Request,
    part_id: UUID,
    db: DbSession,
    ws: CurrentWorkspace,
    user: CurrentUser,
):
    from sqlalchemy import func
    from sqlalchemy import select as sa_select

    from app.domain.attachments.models import Attachment
    from app.domain.custom_fields.models import CustomField as CF
    from app.domain.tags.models import TagLink

    p = require_resource_access(db, Part, part_id, ws=ws, user=user, role="admin", label="part")
    reserved = total_for_part(db, workspace_id=ws.id, part_id=p.id, status="reserved")
    if reserved > 0:
        raise_http(
            status.HTTP_409_CONFLICT,
            code=ErrorCodes.PART_HAS_RESERVED_STOCK,
            message="part has reserved stock; release reservations first",
            blocking=[{"part_id": str(p.id), "quantity": quantity_out(reserved)}],
        )

    p.archived_at = utcnow()

    # Observability: log how many polymorphic rows are associated with the
    # archived part so operators can gauge orphan risk without a full scan.
    def _count(Model, ws_id, obj_id):
        return db.execute(
            sa_select(func.count()).select_from(Model).where(
                Model.workspace_id == ws_id,
                Model.object_id == obj_id,
            )
        ).scalar_one()

    logger.info(
        "part archived",
        extra={
            "workspace_id": str(ws.id),
            "part_id": str(p.id),
            "polymorphic_attachments": _count(Attachment, ws.id, p.id),
            "polymorphic_custom_fields": _count(CF, ws.id, p.id),
            "polymorphic_tag_links": _count(TagLink, ws.id, p.id),
        },
    )

    _audit_log(
        db,
        ws=ws,
        user=user,
        action="part.archived",
        target_type="part",
        target_ids=[p.id],
        request_id=getattr(request.state, "request_id", None),
    )
    return ok(None, "archived")


@router.post("/{part_id}/restore")
def restore_part(
    request: Request,
    part_id: UUID,
    db: DbSession,
    ws: CurrentWorkspace,
    user: CurrentUser,
):
    p = require_resource_access(db, Part, part_id, ws=ws, user=user, role="admin", label="part")
    p.archived_at = None
    _audit_log(
        db,
        ws=ws,
        user=user,
        action="part.restored",
        target_type="part",
        target_ids=[p.id],
        request_id=getattr(request.state, "request_id", None),
    )
    return ok(None, "restored")


@router.post("/bulk-delete", dependencies=[Depends(require_role("admin"))])
@limiter.limit("30/minute", key_func=workspace_key)
def bulk_delete_parts(
    request: Request,
    payload: BulkDeleteIn,
    db: DbSession,
    ws: CurrentWorkspace,
    user: CurrentUser,
):
    """Soft-delete (archive) the listed parts in one shot.

    Hard-deleting would foreign-key-cascade into stock_entries / lots /
    order_entries / bom_entries — the user can already filter
    `/parts/archived` to review or restore.

    Workspace-scoped: ids that don't belong to this workspace are not
    visible and land in ``not_found_ids`` (no information leak about
    other workspaces — the shape is the same as for truly missing IDs).

    Response buckets:
    - ``archived_ids``       — IDs that were active and are now archived.
    - ``already_archived_ids`` — IDs that existed in this workspace but
                               were already archived (no-op).
    - ``not_found_ids``      — IDs not found in this workspace (either
                               truly missing OR owned by another workspace
                               — deliberately indistinguishable).
    """
    now = utcnow()
    requested = set(payload.part_ids)

    rows = (
        db.query(Part)
        .filter(Part.workspace_id == ws.id, Part.id.in_(requested))
        .all()
    )
    found_ids = {p.id for p in rows}

    archived_ids = []
    already_archived_ids = []
    for p in rows:
        if p.archived_at is None:
            p.archived_at = now
            archived_ids.append(p.id)
        else:
            already_archived_ids.append(p.id)

    not_found_ids = [pid for pid in requested if pid not in found_ids]

    # Emit one audit row for the whole bulk operation.
    all_touched = archived_ids + already_archived_ids
    _audit_log(
        db,
        ws=ws,
        user=user,
        action="part.bulk_archived",
        target_type="part",
        target_ids=all_touched or None,
        comment=(
            f"not_found={len(not_found_ids)} "
            f"already_archived={len(already_archived_ids)}"
        ) if (not_found_ids or already_archived_ids) else None,
        request_id=getattr(request.state, "request_id", None),
    )

    return ok(
        {
            "archived_ids": [str(i) for i in archived_ids],
            "already_archived_ids": [str(i) for i in already_archived_ids],
            "not_found_ids": [str(i) for i in not_found_ids],
        },
        f"archived {len(archived_ids)}",
    )


_BAG_SIG_RE = re.compile(r"[a-f0-9]{64}")


def _is_valid_bag_signature(s: str) -> bool:
    """Return True iff ``s`` is a 64-char lowercase hex string (SHA-256 digest)."""
    return bool(_BAG_SIG_RE.fullmatch(s))


@router.get("/by-bag-signature/{signature}")
def find_by_bag_signature(signature: str, db: DbSession, ws: CurrentWorkspace):
    """Look up the most recent stock_entry whose bag_signature matches.
    Used by the scan-import UI: when the operator scans the same physical
    bag again, the frontend hits this endpoint to surface the prior
    import inline instead of waiting for the bulk-import POST to come
    back with a `bag_rescan` status."""
    if not _is_valid_bag_signature(signature):
        # SHA-256 hex digest is exactly 64 lower-case hex chars.  Reject
        # anything that doesn't match (old code accepted upper-case via
        # .isalnum(); tightened by BE2-015).
        return ok(None)
    prior = db.execute(
        select(StockEntry)
        .where(StockEntry.workspace_id == ws.id)
        .where(StockEntry.bag_signature == signature)
        .order_by(StockEntry.occurred_at.desc())
        .limit(1)
    ).scalars().first()
    if prior is None:
        return ok(None)
    return ok({
        "part_id": str(prior.part_id),
        "lot_id": str(prior.lot_id) if prior.lot_id else None,
        "storage_location_id": (
            str(prior.storage_location_id) if prior.storage_location_id else None
        ),
        "quantity": quantity_out(prior.quantity_delta or 0),
    })


@router.get("/{part_id}/stock")
def part_stock(part_id: UUID, db: DbSession, ws: CurrentWorkspace):
    p = _get_part(db, ws.id, part_id, include_archived=True)
    rows = stock_summary_for_part(db, workspace_id=ws.id, part_id=p.id)
    return ok(
        {
            "total_on_hand": quantity_out(
                total_for_part(db, workspace_id=ws.id, part_id=p.id)
            ),
            "rows": [
                {
                    "storage_location_id": (
                        str(r["storage_location_id"])
                        if r["storage_location_id"]
                        else None
                    ),
                    "lot_id": str(r["lot_id"]) if r["lot_id"] else None,
                    "quantity": quantity_out(r["quantity"]),
                }
                for r in rows
            ],
        }
    )


@router.get("/{part_id}/lots")
def part_lots(part_id: UUID, db: DbSession, ws: CurrentWorkspace):
    from app.domain.lots.models import Lot
    p = _get_part(db, ws.id, part_id, include_archived=True)
    lots = list(
        db.execute(
            select(Lot)
            .where(Lot.workspace_id == ws.id)
            .where(Lot.part_id == p.id)
            .order_by(Lot.created_at.desc())
        ).scalars()
    )
    return ok(
        [
            {
                "id": str(lot.id),
                "name": lot.name,
                "serial_number": lot.serial_number,
                "purchase_quantity": quantity_out(lot.purchase_quantity),
                "purchase_unit_cost": (
                    float(lot.purchase_unit_cost)
                    if lot.purchase_unit_cost is not None
                    else None
                ),
                "purchase_currency": lot.purchase_currency,
                "expiration_date": lot.expiration_date.isoformat()
                if lot.expiration_date
                else None,
                "comments": lot.comments,
                "parent_lot_id": str(lot.parent_lot_id) if lot.parent_lot_id else None,
                "source_type": lot.source_type,
                "created_at": lot.created_at.isoformat(),
            }
            for lot in lots
        ]
    )

@router.get("/{part_id}/activity")
def part_activity(
    request: Request,
    part_id: UUID,
    db: DbSession,
    ws: CurrentWorkspace,
    limit: int = Query(default=_DEFAULT_LIMIT, ge=1, le=_MAX_LIMIT),
    before_occurred_at: str | None = Query(default=None),
    before_id: UUID | None = Query(default=None),
):
    # Read endpoint — let archived parts surface their history too.
    p = _get_part(db, ws.id, part_id, include_archived=True)

    stmt = (
        select(StockEntry)
        .where(StockEntry.workspace_id == ws.id)
        .where(StockEntry.part_id == p.id)
    )
    return ok(route_activity(
        request,
        db,
        stmt,
        before_occurred_at=before_occurred_at,
        before_id=before_id,
        limit=limit,
        entity=p,
        created_kind="part_created",
        updated_kind="part_updated",
    ))
