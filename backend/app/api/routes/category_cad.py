"""A category's package -> footprint map — `/api/categories/{id}/package-footprints`.

Split out of `categories.py` so the CRUD module stays small; mounted on
the same prefix with the same member gate (`main.py`). No path overlap:
every route here has a `/package-footprints` segment.

The map feeds the KiCad footprint resolution (`domain/eda/cad_defaults.py`,
ADR-0037): a part with no footprint of its own gets the one its category
— or the nearest ancestor — maps its normalised `package` spec to. The
category's hosted default SYMBOL is not here: it is a column, written
through `PATCH /api/categories/{id}` (`default_symbol_id`).

Thin routes: validation and queries live in `domain/categories/cad.py`.
Every change writes one `audit_log` row; an idempotent PUT that changes
nothing writes none.
"""
from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Request, Response, status

from app.core.deps import CurrentUser, CurrentWorkspace, DbSession
from app.core.ratelimit import limiter, workspace_key
from app.core.responses import Envelope, ok
from app.domain.audit.service import log as _audit_log
from app.domain.categories import cad as category_cad
from app.domain.categories import service as categories_service
from app.domain.categories.schemas import PackageFootprintIn

router = APIRouter()

# The categories router's write ceiling.
_WRITE_RATE = "30/minute"


@router.get("/{category_id}/package-footprints")
def list_package_footprints(
    category_id: UUID,
    db: DbSession,
    ws: CurrentWorkspace,
) -> Envelope[list[dict]]:
    """The category's own entries, then the ones it inherits.

    Each entry: `package`, `footprint_id`, `footprint_name`,
    `footprint_ref` (the KiCad ref the HTTP library emits),
    `footprint_archived`, `footprint_source`, `category_id` (where it is
    defined) and `inherited`. An inherited entry is listed only for a
    package no nearer category maps.
    """
    category = categories_service.get_category(db, ws=ws, category_id=category_id)
    entries = category_cad.package_entries(db, ws=ws, category=category)
    return ok([entry.as_dict() for entry in entries])


@router.put("/{category_id}/package-footprints/{package}")
@limiter.limit(_WRITE_RATE, key_func=workspace_key)
def put_package_footprint(
    request: Request,
    response: Response,
    category_id: UUID,
    package: str,
    payload: PackageFootprintIn,
    db: DbSession,
    ws: CurrentWorkspace,
    user: CurrentUser,
) -> Envelope[dict]:
    """Map `package` to a hosted footprint on this category.

    `package` is normalised before it is stored (`0402 (1005 Metric)`
    -> `0402`); the response carries the stored form. 201 when the entry
    is new, 200 when it was re-pointed or already pointed there.
    """
    category = category_cad.active_category(db, ws=ws, category_id=category_id)
    code = category_cad.normalized_package(package)
    row, footprint, outcome = category_cad.set_package_footprint(
        db,
        ws=ws,
        category=category,
        package=code,
        footprint_id=payload.footprint_id,
        user_id=user.id,
    )
    if outcome != "unchanged":
        _audit_log(
            db,
            ws=ws,
            user=user,
            action="category.package_footprint_set",
            target_type="part_category",
            target_ids=[category.id],
            comment=f"package={code} footprint_id={footprint.id} {outcome}",
            request_id=getattr(request.state, "request_id", None),
        )
    if outcome == "created":
        response.status_code = status.HTTP_201_CREATED
    entry = next(
        e
        for e in category_cad.package_entries(db, ws=ws, category=category)
        if e.package == row.package and not e.inherited
    )
    return ok({**entry.as_dict(), "outcome": outcome})


@router.delete("/{category_id}/package-footprints/{package}")
@limiter.limit(_WRITE_RATE, key_func=workspace_key)
def delete_package_footprint(
    request: Request,
    category_id: UUID,
    package: str,
    db: DbSession,
    ws: CurrentWorkspace,
    user: CurrentUser,
) -> Envelope[None]:
    """Remove this category's own entry. Parts here then fall back to an
    ancestor's entry for the same package, if any, else to the category's
    `default_footprint_ref`."""
    category = category_cad.active_category(db, ws=ws, category_id=category_id)
    code = category_cad.normalized_package(package)
    row = category_cad.remove_package_footprint(
        db, ws=ws, category=category, package=code
    )
    _audit_log(
        db,
        ws=ws,
        user=user,
        action="category.package_footprint_removed",
        target_type="part_category",
        target_ids=[category.id],
        comment=f"package={code} footprint_id={row.footprint_id}",
        request_id=getattr(request.state, "request_id", None),
    )
    return ok(None, "deleted")
