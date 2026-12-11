"""EDA libraries — `/api/eda` plus the per-part config under `/api/parts`.

Two routers in one module, mounted separately in `main.py` (the shape
`sourcing.py` uses): `router` owns the workspace-wide library at
`/api/eda`, `parts_router` owns `/api/parts/{part_id}/eda`. They live
together because the part config is meaningless without the library it
points into, and splitting them would put one small service behind two
route modules.

Thin routes: every query, conflict check and file validation lives in
`app/domain/eda/{service,storage}.py`. Writes are member-gated by
`_member_gate` in `main.py` and rate-limited per workspace.

Uploads take the text-CAD lane in `domain/eda/storage.py`, NOT the
magic-byte validators in `attachments.py` / `parts/services/assets.py`.
KiCad libraries are text and have no magic number; the binary
allow-lists those two enforce are load-bearing for formats a browser
will render, and must not be loosened to let these through.
"""
from __future__ import annotations

import os
from typing import Literal
from urllib.parse import quote
from uuid import UUID

from fastapi import (
    APIRouter,
    File,
    Form,
    Query,
    Request,
    Response,
    UploadFile,
    status,
)
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse
from sqlalchemy import select

from app.api.routes._eda_shared import audit as _audit
from app.api.routes._eda_shared import check_cad_override as _check_cad_override
from app.api.routes._eda_shared import patch_comment as _patch_comment
from app.api.routes._eda_shared import read_upload as _read_upload
from app.api.routes._parts_shared import get_part as _get_part
from app.core.config import settings
from app.core.deps import CurrentUser, CurrentWorkspace, DbSession
from app.core.errors import ErrorCodes, raise_http
from app.core.ratelimit import limiter, workspace_key
from app.core.responses import Envelope, ok
from app.domain.eda import (
    cad_defaults,
    geometry_dedupe,
    kicad_library,
    kicad_refs,
    model_fit,
    model_placement,
    pcm,
    render,
    spice_binding_read,
    spice_models,
    storage,
)
from app.domain.eda import service as eda_service
from app.domain.eda.models import EdaDatafile, EdaFootprint, EdaSymbol
from app.domain.eda.schemas import (
    EdaDatafileOut,
    EdaDatafilePatch,
    EdaFootprintModelIn,
    EdaFootprintModelOut,
    EdaFootprintOut,
    EdaFootprintPatch,
    EdaSymbolOut,
    EdaSymbolPatch,
    PartEdaIn,
    PartEdaOut,
)

router = APIRouter()
parts_router = APIRouter()

# The `source` an upload may ask for — `models.UPLOAD_SOURCES`.
UploadSource = Literal["manual", "canonical"]

# Uploads are heavier than a JSON write (a megabyte of parsing), so they
# get their own tighter bucket.
_UPLOAD_RATE = "20/minute"
_CONFIG_RATE = "60/minute"


# ---------------------------------------------------------------------
# Symbols
# ---------------------------------------------------------------------


@router.get("/symbols")
def list_symbols(
    db: DbSession,
    ws: CurrentWorkspace,
    include_archived: bool = Query(default=False),
    limit: int = Query(default=200, le=1000),
) -> Envelope[list[EdaSymbolOut]]:
    rows = eda_service.list_entries(
        db, ws=ws, Model=EdaSymbol, include_archived=include_archived, limit=limit
    )
    return ok([EdaSymbolOut.model_validate(row) for row in rows])


@router.post("/symbols", status_code=status.HTTP_201_CREATED)
@limiter.limit(_UPLOAD_RATE, key_func=workspace_key)
async def upload_symbol(
    request: Request,
    response: Response,
    db: DbSession,
    ws: CurrentWorkspace,
    user: CurrentUser,
    file: UploadFile = File(...),
    name: str | None = Form(default=None, max_length=200),
    category_id: UUID | None = Form(default=None),
    source: UploadSource = Form(default="manual"),
) -> Envelope[EdaSymbolOut]:
    """Upload one schematic symbol.

    Accepts a `.kicad_sym` carrying a single symbol, or a bare
    `(symbol …)` node. The stored file is always the bare entry
    re-emitted, so the library has one shape however it was fed. A
    multi-symbol library is refused with `eda.multiple_symbols` — that
    needs the zip importer, not this endpoint.

    Re-uploading identical bytes under the same name answers 200 with
    the existing row instead of 201.

    `source` is `manual` (default) or `canonical` — the label
    `scripts/cad_canonical_seed.py` puts on copies of official KiCad
    entries. Not applied on the 200 dedupe path, like `category_id`.
    """
    contents = await _read_upload(file, kind=storage.SYMBOL_KIND)
    # Parsing + re-emitting attacker-supplied text is CPU-bound; keep it
    # off the event loop — prod runs a single uvicorn worker, so a slow
    # validation inline would stall the whole API (P2 security review).
    parsed_name, data = await run_in_threadpool(storage.canonical_symbol, contents)
    # Digest now, write the blob only after the row insert succeeds —
    # writing first left an orphan file on every 409/404 rejection
    # (P2 security review MEDIUM-2).
    sha, size = storage.digest(data)
    # Plan item 12: an entry with the same geometry signature (+ 3D model,
    # + class when a category is given) is answered, not duplicated.
    twin = await run_in_threadpool(
        geometry_dedupe.existing_twin, db, ws=ws, kind="symbol", data=data,
        category_id=category_id, source=source, name=name or parsed_name,
    )
    if twin is not None:
        response.status_code = status.HTTP_200_OK
        return ok(EdaSymbolOut.model_validate(twin).model_copy(update={"found_existing": True}))

    row, created = eda_service.upload_entry(
        db,
        ws=ws,
        Model=EdaSymbol,
        user_id=user.id,
        name=name or parsed_name,
        sha256=sha,
        size_bytes=size,
        category_id=category_id,
        source=source,
    )
    storage.store(ws.id, data, kind=storage.SYMBOL_KIND)
    if created:
        _audit(
            request,
            db,
            ws,
            user,
            action="eda_symbol.uploaded",
            target_type="eda_symbol",
            target_id=row.id,
            comment=f"sha256={sha}" + (f" source={source}" if source != "manual" else ""),
        )
    else:
        response.status_code = status.HTTP_200_OK
    return ok(EdaSymbolOut.model_validate(row))


@router.patch("/symbols/{symbol_id}")
@limiter.limit(_CONFIG_RATE, key_func=workspace_key)
def patch_symbol(
    request: Request,
    symbol_id: UUID,
    payload: EdaSymbolPatch,
    db: DbSession,
    ws: CurrentWorkspace,
    user: CurrentUser,
) -> Envelope[EdaSymbolOut]:
    row = eda_service.update_entry(
        db, ws=ws, Model=EdaSymbol, entry_id=symbol_id, user_id=user.id, payload=payload
    )
    _audit(
        request,
        db,
        ws,
        user,
        action="eda_symbol.updated",
        target_type="eda_symbol",
        target_id=row.id,
        comment=_patch_comment(payload),
    )
    return ok(EdaSymbolOut.model_validate(row))


@router.post("/symbols/{symbol_id}/archive")
@limiter.limit(_CONFIG_RATE, key_func=workspace_key)
def archive_symbol(
    request: Request,
    symbol_id: UUID,
    db: DbSession,
    ws: CurrentWorkspace,
    user: CurrentUser,
) -> Envelope[None]:
    row = eda_service.archive_entry(
        db, ws=ws, Model=EdaSymbol, entry_id=symbol_id, user_id=user.id
    )
    _audit(
        request,
        db,
        ws,
        user,
        action="eda_symbol.archived",
        target_type="eda_symbol",
        target_id=row.id,
    )
    return ok(None, "archived")


@router.post("/symbols/{symbol_id}/restore")
@limiter.limit(_CONFIG_RATE, key_func=workspace_key)
def restore_symbol(
    request: Request,
    symbol_id: UUID,
    db: DbSession,
    ws: CurrentWorkspace,
    user: CurrentUser,
) -> Envelope[None]:
    """Un-archive. 409 when the freed name has since been claimed by
    another active symbol — see `service.restore_entry`."""
    row = eda_service.restore_entry(
        db, ws=ws, Model=EdaSymbol, entry_id=symbol_id, user_id=user.id
    )
    _audit(
        request,
        db,
        ws,
        user,
        action="eda_symbol.restored",
        target_type="eda_symbol",
        target_id=row.id,
    )
    return ok(None, "restored")


# ---------------------------------------------------------------------
# Footprints
# ---------------------------------------------------------------------


@router.get("/footprints")
def list_footprints(
    db: DbSession,
    ws: CurrentWorkspace,
    include_archived: bool = Query(default=False),
    limit: int = Query(default=200, le=1000),
) -> Envelope[list[EdaFootprintOut]]:
    rows = eda_service.list_entries(
        db, ws=ws, Model=EdaFootprint, include_archived=include_archived, limit=limit
    )
    return ok([EdaFootprintOut.model_validate(row) for row in rows])


@router.post("/footprints", status_code=status.HTTP_201_CREATED)
@limiter.limit(_UPLOAD_RATE, key_func=workspace_key)
async def upload_footprint(
    request: Request,
    response: Response,
    db: DbSession,
    ws: CurrentWorkspace,
    user: CurrentUser,
    file: UploadFile = File(...),
    name: str | None = Form(default=None, max_length=200),
    category_id: UUID | None = Form(default=None),
    source: UploadSource = Form(default="manual"),
) -> Envelope[EdaFootprintOut]:
    """Upload one `.kicad_mod` footprint. `(module …)` — the pre-6.0
    spelling — is accepted too."""
    contents = await _read_upload(file, kind=storage.FOOTPRINT_KIND)
    # Off the event loop for the same reason as the symbol handler.
    parsed_name, data = await run_in_threadpool(storage.canonical_footprint, contents)
    # Digest first, blob written after the row insert — see the symbol
    # handler.
    sha, size = storage.digest(data)
    # Plan item 12: an entry with the same geometry signature (+ 3D model,
    # + class when a category is given) is answered, not duplicated.
    twin = await run_in_threadpool(
        geometry_dedupe.existing_twin, db, ws=ws, kind="footprint", data=data,
        category_id=category_id, source=source, name=name or parsed_name,
    )
    if twin is not None:
        response.status_code = status.HTTP_200_OK
        return ok(EdaFootprintOut.model_validate(twin).model_copy(update={"found_existing": True}))

    row, created = eda_service.upload_entry(
        db,
        ws=ws,
        Model=EdaFootprint,
        user_id=user.id,
        name=name or parsed_name,
        sha256=sha,
        size_bytes=size,
        category_id=category_id,
        source=source,
    )
    storage.store(ws.id, data, kind=storage.FOOTPRINT_KIND)
    if created:
        _audit(
            request,
            db,
            ws,
            user,
            action="eda_footprint.uploaded",
            target_type="eda_footprint",
            target_id=row.id,
            comment=f"sha256={sha}" + (f" source={source}" if source != "manual" else ""),
        )
    else:
        response.status_code = status.HTTP_200_OK
    return ok(EdaFootprintOut.model_validate(row))


@router.patch("/footprints/{footprint_id}")
@limiter.limit(_CONFIG_RATE, key_func=workspace_key)
def patch_footprint(
    request: Request,
    footprint_id: UUID,
    payload: EdaFootprintPatch,
    db: DbSession,
    ws: CurrentWorkspace,
    user: CurrentUser,
) -> Envelope[EdaFootprintOut]:
    row = eda_service.update_entry(
        db,
        ws=ws,
        Model=EdaFootprint,
        entry_id=footprint_id,
        user_id=user.id,
        payload=payload,
    )
    _audit(
        request,
        db,
        ws,
        user,
        action="eda_footprint.updated",
        target_type="eda_footprint",
        target_id=row.id,
        comment=_patch_comment(payload),
    )
    return ok(EdaFootprintOut.model_validate(row))


@router.post("/footprints/{footprint_id}/archive")
@limiter.limit(_CONFIG_RATE, key_func=workspace_key)
def archive_footprint(
    request: Request,
    footprint_id: UUID,
    db: DbSession,
    ws: CurrentWorkspace,
    user: CurrentUser,
) -> Envelope[None]:
    row = eda_service.archive_entry(
        db, ws=ws, Model=EdaFootprint, entry_id=footprint_id, user_id=user.id
    )
    _audit(
        request,
        db,
        ws,
        user,
        action="eda_footprint.archived",
        target_type="eda_footprint",
        target_id=row.id,
    )
    return ok(None, "archived")


@router.post("/footprints/{footprint_id}/restore")
@limiter.limit(_CONFIG_RATE, key_func=workspace_key)
def restore_footprint(
    request: Request,
    footprint_id: UUID,
    db: DbSession,
    ws: CurrentWorkspace,
    user: CurrentUser,
) -> Envelope[None]:
    row = eda_service.restore_entry(
        db, ws=ws, Model=EdaFootprint, entry_id=footprint_id, user_id=user.id
    )
    _audit(
        request,
        db,
        ws,
        user,
        action="eda_footprint.restored",
        target_type="eda_footprint",
        target_id=row.id,
    )
    return ok(None, "restored")


# ---------------------------------------------------------------------
# Footprint ↔ 3D model links
# ---------------------------------------------------------------------


@router.get("/footprints/{footprint_id}/models")
def list_footprint_models(
    footprint_id: UUID,
    db: DbSession,
    ws: CurrentWorkspace,
) -> Envelope[list[EdaFootprintModelOut]]:
    footprint = eda_service.get_entry(
        db, ws=ws, Model=EdaFootprint, entry_id=footprint_id
    )
    rows = eda_service.list_footprint_models(db, ws=ws, footprint=footprint)
    return ok([EdaFootprintModelOut.model_validate(row) for row in rows])


@router.post("/footprints/{footprint_id}/models")
@limiter.limit(_CONFIG_RATE, key_func=workspace_key)
def link_footprint_model(
    request: Request,
    footprint_id: UUID,
    payload: EdaFootprintModelIn,
    db: DbSession,
    ws: CurrentWorkspace,
    user: CurrentUser,
) -> Envelope[list[EdaFootprintModelOut]]:
    """Attach a STEP or WRL model to a footprint. Idempotent — re-linking
    a pair moves it to the given position."""
    footprint = eda_service.link_footprint_model(
        db,
        ws=ws,
        footprint_id=footprint_id,
        datafile_id=payload.datafile_id,
        position=payload.position,
        user_id=user.id,
    )
    _audit(
        request,
        db,
        ws,
        user,
        action="eda_footprint.updated",
        target_type="eda_footprint",
        target_id=footprint.id,
        comment=f"model_linked={payload.datafile_id}",
    )
    rows = eda_service.list_footprint_models(db, ws=ws, footprint=footprint)
    return ok([EdaFootprintModelOut.model_validate(row) for row in rows])


@router.delete("/footprints/{footprint_id}/models/{datafile_id}")
@limiter.limit(_CONFIG_RATE, key_func=workspace_key)
def unlink_footprint_model(
    request: Request,
    footprint_id: UUID,
    datafile_id: UUID,
    db: DbSession,
    ws: CurrentWorkspace,
    user: CurrentUser,
) -> Envelope[None]:
    footprint = eda_service.unlink_footprint_model(
        db,
        ws=ws,
        footprint_id=footprint_id,
        datafile_id=datafile_id,
        user_id=user.id,
    )
    _audit(
        request,
        db,
        ws,
        user,
        action="eda_footprint.updated",
        target_type="eda_footprint",
        target_id=footprint.id,
        comment=f"model_unlinked={datafile_id}",
    )
    return ok(None, "deleted")


# ---------------------------------------------------------------------
# Data files (3D models + SPICE)
# ---------------------------------------------------------------------


@router.get("/datafiles")
def list_datafiles(
    db: DbSession,
    ws: CurrentWorkspace,
    include_archived: bool = Query(default=False),
    limit: int = Query(default=200, le=1000),
) -> Envelope[list[EdaDatafileOut]]:
    rows = eda_service.list_entries(
        db, ws=ws, Model=EdaDatafile, include_archived=include_archived, limit=limit
    )
    return ok([EdaDatafileOut.model_validate(row) for row in rows])


@router.post("/datafiles", status_code=status.HTTP_201_CREATED)
@limiter.limit(_UPLOAD_RATE, key_func=workspace_key)
async def upload_datafile(
    request: Request,
    response: Response,
    db: DbSession,
    ws: CurrentWorkspace,
    user: CurrentUser,
    file: UploadFile = File(...),
    name: str | None = Form(default=None, max_length=200),
) -> Envelope[EdaDatafileOut]:
    """Upload a 3D model (STEP / WRL) or a SPICE model.

    The kind comes from the filename extension — the three formats share
    no reliable byte-level discriminator, so guessing from content would
    be worse than asking. `name` defaults to the uploaded filename.
    """
    kind = storage.datafile_kind_from_filename(file.filename)
    contents = await _read_upload(file, kind=kind)
    data = storage.validated_datafile(kind, contents)
    # Digest first, blob written after the row insert — see the symbol
    # handler.
    sha, size = storage.digest(data)

    row, created = eda_service.upload_entry(
        db,
        ws=ws,
        Model=EdaDatafile,
        user_id=user.id,
        name=name or _basename(file.filename) or f"{kind}-{sha[:8]}",
        sha256=sha,
        size_bytes=size,
        kind=kind,
    )
    storage.store(ws.id, data, kind=kind)
    if created:
        _audit(
            request,
            db,
            ws,
            user,
            action="eda_datafile.uploaded",
            target_type="eda_datafile",
            target_id=row.id,
            comment=f"kind={kind},sha256={sha}",
        )
    else:
        response.status_code = status.HTTP_200_OK
    return ok(EdaDatafileOut.model_validate(row))


def _basename(filename: str | None) -> str:
    """The client-supplied filename, stripped of any path and capped to
    the column width. Never used to build a path — files are stored
    under their content hash — only as the row's display name."""
    if not filename:
        return ""
    return os.path.basename(filename.replace("\\", "/")).strip()[:200]


@router.patch("/datafiles/{datafile_id}")
@limiter.limit(_CONFIG_RATE, key_func=workspace_key)
def patch_datafile(
    request: Request,
    datafile_id: UUID,
    payload: EdaDatafilePatch,
    db: DbSession,
    ws: CurrentWorkspace,
    user: CurrentUser,
) -> Envelope[EdaDatafileOut]:
    row = eda_service.update_entry(
        db,
        ws=ws,
        Model=EdaDatafile,
        entry_id=datafile_id,
        user_id=user.id,
        payload=payload,
    )
    _audit(
        request,
        db,
        ws,
        user,
        action="eda_datafile.updated",
        target_type="eda_datafile",
        target_id=row.id,
        comment=_patch_comment(payload),
    )
    return ok(EdaDatafileOut.model_validate(row))


@router.post("/datafiles/{datafile_id}/archive")
@limiter.limit(_CONFIG_RATE, key_func=workspace_key)
def archive_datafile(
    request: Request,
    datafile_id: UUID,
    db: DbSession,
    ws: CurrentWorkspace,
    user: CurrentUser,
) -> Envelope[None]:
    row = eda_service.archive_entry(
        db, ws=ws, Model=EdaDatafile, entry_id=datafile_id, user_id=user.id
    )
    _audit(
        request,
        db,
        ws,
        user,
        action="eda_datafile.archived",
        target_type="eda_datafile",
        target_id=row.id,
    )
    return ok(None, "archived")


@router.post("/datafiles/{datafile_id}/restore")
@limiter.limit(_CONFIG_RATE, key_func=workspace_key)
def restore_datafile(
    request: Request,
    datafile_id: UUID,
    db: DbSession,
    ws: CurrentWorkspace,
    user: CurrentUser,
) -> Envelope[None]:
    row = eda_service.restore_entry(
        db, ws=ws, Model=EdaDatafile, entry_id=datafile_id, user_id=user.id
    )
    _audit(
        request,
        db,
        ws,
        user,
        action="eda_datafile.restored",
        target_type="eda_datafile",
        target_id=row.id,
    )
    return ok(None, "restored")


# ---------------------------------------------------------------------
# KiCad client configuration
# ---------------------------------------------------------------------


@router.get("/kicad-setup")
def kicad_setup(ws: CurrentWorkspace) -> Envelope[dict]:
    """Everything needed to write a `.kicad_httplib` file, minus the token.

    A token's plaintext exists exactly once, in the response that minted
    it (`POST /api/tokens`), and is never recoverable afterwards — so
    the server cannot hand out a ready-to-use library file. What it can
    hand out is the rest of the file, with a placeholder where the
    secret goes; the settings UI merges in the freshly-minted plaintext
    client-side and offers the result as a download.

    `categories_ttl` / `parts_ttl` are surfaced separately from the
    example so the UI can show them without parsing the blob. They are
    the client's cache lifetimes, and the reason a workstation that
    leaves the chooser open doesn't hammer `/kicad-api`.

    The `pcm_*` keys describe the other half of the setup — the add-on
    package that ships the actual library files the HTTP library only
    names. Its URL carries the token in the path, so its placeholder is
    a different one: that surface accepts read-only tokens alone.

    `mcp_url` is the third thing a token opens, and the odd one out: it
    is not KiCad's at all. It rides along because the settings page that
    reads this endpoint is where a user has a freshly-minted token in
    hand, and the MCP endpoint is the other place to paste it. It is
    null when `MCP_ENABLED` is false, which is the difference between
    "here is the URL" and a page advertising a path that 404s.
    """
    base_url = settings().APP_BASE_URL.rstrip("/")
    root_url = f"{base_url}{kicad_library.API_PREFIX}"

    # Imported here rather than at module scope for the reason
    # `app/main.py` gives at its own `from app.mcp import server` — that
    # module builds the tool registry at import time, and pulling it in
    # through a route module would move that work ahead of the Sentry
    # init `main.py` sequences it after. By request time it is already
    # imported, so this costs a dict lookup.
    # `tests/test_deploy_nginx_routes.py:70` reaches for MCP_PATH the
    # same way.
    from app.mcp.server import MCP_PATH

    return ok(
        {
            "root_url": root_url,
            "categories_ttl": kicad_library.CATEGORIES_TTL_SECONDS,
            "parts_ttl": kicad_library.PARTS_TTL_SECONDS,
            "pcm_repository_url_template": pcm.document_url(
                pcm.READ_ONLY_TOKEN_PLACEHOLDER, pcm.REPOSITORY_DOCUMENT
            ),
            "pcm_package_identifier": kicad_refs.package_identifier(ws.id),
            # SPICE is the one reference the package can't fix up for
            # itself: `Sim.Library` is served as JSON by the HTTP library,
            # not stored in bytes we rewrite at build time. So the user
            # sets one path variable, and this is the value.
            "pcm_spice_path_variable": kicad_refs.SPICE_PATH_VAR.strip("${}"),
            "pcm_spice_path_value": kicad_refs.pcm_spice_dir(
                kicad_refs.package_identifier(ws.id)
            ),
            "read_only_note": (
                "The PCM sends no authentication headers, so the repository "
                "URL carries the token in its path. Only read-only tokens are "
                "accepted there — a full-access token pasted into this URL is "
                "rejected the same way an invalid one is."
            ),
            "mcp_url": f"{base_url}{MCP_PATH}" if settings().MCP_ENABLED else None,
            "mcp_note": (
                "The same token authenticates the MCP endpoint, for AI "
                "agents: point an MCP client at this URL over streamable "
                "HTTP with `Authorization: Bearer <token>`. A read-only "
                "token there permits the read tools only."
            ),
            "example": {
                "meta": {"version": 1.0},
                "name": f"{ws.name} (stockManager)",
                "source": {
                    "type": "REST_API",
                    "api_version": "v1",
                    "root_url": root_url,
                    "token": kicad_library.TOKEN_PLACEHOLDER,
                    "timeout_parts_seconds": kicad_library.PARTS_TTL_SECONDS,
                    "timeout_categories_seconds": kicad_library.CATEGORIES_TTL_SECONDS,
                },
            },
        }
    )


# ---------------------------------------------------------------------
# 2D preview images
#
# The CAD tab draws hosted symbols and footprints exactly as KiCad does,
# by rendering them through kicad-cli in the `kicad-render` sidecar and
# serving the SVG it produces. `domain/eda/render.py` owns the sidecar
# call and the content-addressed SVG cache; these routes are the thin
# HTTP edge on top of it.
#
# Two things about these responses are load-bearing:
#
# * **`image/svg+xml` + `nosniff`, and the client renders it via `<img>`.**
#   The SVG is generated by kicad-cli from attacker-supplied stored
#   geometry and served from our own origin. An SVG opened as a document
#   can run script, so the frontend loads it in an `<img>` (which never
#   executes script) and `nosniff` stops a browser reinterpreting it as
#   anything else. See `web/src/components/eda/SvgPreview.tsx`.
# * **`private`, not `public`.** These URLs are keyed by row id rather
#   than content, so the bytes behind one change when the entry is
#   renamed or re-uploaded, and they are workspace-scoped. A short
#   private window absorbs the viewer's re-fetches without letting a
#   shared cache hold another workspace's geometry.
# ---------------------------------------------------------------------

# Long enough to cover a tab switch or a remount, short enough that a
# rename shows up without a hard reload.
_PREVIEW_CACHE_CONTROL = "private, max-age=300"

# Generous, because a preview is a read the UI fires on every selection
# change and the 300 s private cache already absorbs remounts. It exists
# to bound the one thing these routes do that a plain list read does not:
# a cold render — a blocking call to the sidecar's kicad-cli — on the
# single uvicorn worker prod runs.
_PREVIEW_RATE = "120/minute"


def _stored_bytes(ws, entry, *, kind: str) -> bytes:
    """Read an entry's stored blob, or 503.

    The store is content-addressed and append-only, so a missing blob is
    a "can't happen" — which is exactly why it is answered loudly rather
    than with an empty preview. Same stance as `pcm.py::_read_stored`.
    """
    ext = storage.EXT_BY_KIND[kind]
    path = storage.path_for(ws.id, f"{entry.sha256}.{ext}")
    try:
        with open(path, "rb") as handle:
            return handle.read()
    except OSError:
        raise_http(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            code=ErrorCodes.EDA_PREVIEW_UNAVAILABLE,
            message="preview unavailable",
        )


def _svg_response(path: str | None, data: bytes | None) -> Response:
    headers = {
        "Cache-Control": _PREVIEW_CACHE_CONTROL,
        # kicad-cli-rendered SVG derived from user geometry, served from
        # our own origin; never let a browser sniff it into a document. The
        # client renders it via <img>, which cannot execute any script the
        # SVG might carry.
        "X-Content-Type-Options": "nosniff",
        # Defence in depth for the case the <img> stance does not cover: a
        # browser that *navigates* straight to this URL renders the SVG as
        # a same-origin document, where embedded <script> would run. nginx
        # sets a CSP for /api in prod, but this route can be reached without
        # it, so lock it down at the app layer too (SEC2-009, same stance as
        # catalog.py). `sandbox` + `default-src 'none'` leaves nothing but
        # the drawing — no script, no navigation, no framing.
        "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; sandbox",
        "X-Frame-Options": "DENY",
    }
    if path is not None:
        return FileResponse(path, media_type="image/svg+xml", headers=headers)
    return Response(content=data or b"", media_type="image/svg+xml", headers=headers)


def _build_svg(
    ws, row, *, kind: str, storage_kind: str
) -> tuple[str | None, bytes | None]:
    """Read the stored entry and render-or-serve-cached its SVG (sync).

    Runs whole on the threadpool: the blob read and the blocking sidecar
    call both belong off the event loop. A missing blob raises out of
    `_stored_bytes` (503) and propagates cleanly through `run_in_threadpool`.
    """
    raw = _stored_bytes(ws, row, kind=storage_kind)
    return render.get_or_build_svg(ws.id, row.sha256, raw, kind)


async def _svg_preview(ws, row, *, kind: str, storage_kind: str) -> Response:
    """Shared body of the two preview routes: render → SVG response.

    Every `render.RenderError` becomes a 503 "preview unavailable" (a
    too-large SVG a 413): the stored entry is our own validated content, so
    a render failure is a service condition, never the caller's fault.
    """
    try:
        path, data = await run_in_threadpool(
            _build_svg, ws, row, kind=kind, storage_kind=storage_kind
        )
    except render.OutputTooLarge:
        raise_http(
            status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            code=ErrorCodes.EDA_FILE_TOO_LARGE,
            message="preview is too large",
        )
    except render.RenderError:
        raise_http(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            code=ErrorCodes.EDA_PREVIEW_UNAVAILABLE,
            message="preview unavailable",
        )
    return _svg_response(path, data)


@router.get("/symbols/{symbol_id}/preview.svg")
@limiter.limit(_PREVIEW_RATE, key_func=workspace_key)
async def get_symbol_preview(
    request: Request,
    symbol_id: UUID,
    db: DbSession,
    ws: CurrentWorkspace,
) -> Response:
    """The symbol drawn by kicad-cli, as SVG.

    Archived symbols preview too. `get_entry` includes them by design and
    the restore flow depends on it: an operator deciding whether to bring
    an archived symbol back needs to see what it is, and this surface is
    read-only so showing it costs nothing.
    """
    row = eda_service.get_entry(db, ws=ws, Model=EdaSymbol, entry_id=symbol_id)
    return await _svg_preview(ws, row, kind="symbol", storage_kind=storage.SYMBOL_KIND)


@router.get("/footprints/{footprint_id}/preview.svg")
@limiter.limit(_PREVIEW_RATE, key_func=workspace_key)
async def get_footprint_preview(
    request: Request,
    footprint_id: UUID,
    db: DbSession,
    ws: CurrentWorkspace,
) -> Response:
    """The footprint drawn by kicad-cli, as SVG.

    Archived footprints preview too, for the reason given on
    `get_symbol_preview`.
    """
    row = eda_service.get_entry(db, ws=ws, Model=EdaFootprint, entry_id=footprint_id)
    return await _svg_preview(
        ws, row, kind="footprint", storage_kind=storage.FOOTPRINT_KIND
    )


# ---------------------------------------------------------------------
# Serving stored files
#
# Content-addressed under {UPLOAD_DIR}/eda/{ws_id}/{sha}.{ext}, so the
# immutable cache header is safe and an overwrite can't break an
# in-flight request. Mechanics copied from
# `parts_assets.py::get_provider_asset`, with one deliberate difference:
# nothing here is ever served inline. A `.kicad_sym` is attacker-supplied
# text on our own origin — rendering it in a tab would be a same-origin
# XSS, and no viewer wants it inline anyway.
# ---------------------------------------------------------------------


@router.get("/files/{ws_id}/{filename}")
def get_eda_file(
    ws_id: UUID,
    filename: str,
    ws: CurrentWorkspace,
    name: str | None = Query(default=None, max_length=120),
):
    # Workspace-scoped: an operator can only fetch files under their own
    # workspace's folder. The `ws` dep already proves membership in the
    # request's current workspace; this matches them.
    if ws_id != ws.id:
        raise_http(
            status.HTTP_404_NOT_FOUND,
            code=ErrorCodes.EDA_FILE_NOT_FOUND,
            message="file not found",
        )
    # Disallow path traversal — filename must be a flat content-addressed name.
    if "/" in filename or "\\" in filename or filename.startswith("."):
        raise_http(
            status.HTTP_400_BAD_REQUEST,
            code=ErrorCodes.EDA_INVALID_FILENAME,
            message="invalid filename",
        )

    abs_path = storage.path_for(ws_id, filename)
    if not os.path.isfile(abs_path):
        raise_http(
            status.HTTP_404_NOT_FOUND,
            code=ErrorCodes.EDA_FILE_NOT_FOUND,
            message="file not found",
        )

    ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    headers = {
        # Content-addressed → safe to cache for a year, never re-revalidate.
        "Cache-Control": "public, max-age=31536000, immutable",
        "X-Content-Type-Options": "nosniff",
    }
    if name:
        # Restrict to a safe subset and append the stored extension so the
        # saved file opens in KiCad rather than a text editor.
        # ASCII-only: str.isalnum() alone admits Unicode letters, which
        # blow up Starlette's latin-1 header encoding with a 500.
        safe = "".join(
            c for c in name if c.isascii() and (c.isalnum() or c in "._-")
        )[:80] or "library"
        suffix = f".{ext}" if ext and not safe.lower().endswith(f".{ext}") else ""
        headers["Content-Disposition"] = f'attachment; filename="{safe}{suffix}"'
    else:
        # Set the header explicitly rather than relying on Starlette's
        # `content_disposition_type` kwarg — that param was added in
        # 0.36+ and silently no-ops on older versions, leaving the
        # response without a Content-Disposition at all.
        headers["Content-Disposition"] = "attachment"
    return FileResponse(abs_path, media_type="application/octet-stream", headers=headers)


# ---------------------------------------------------------------------
# Per-part EDA configuration — mounted under /api/parts
# ---------------------------------------------------------------------


@parts_router.get("/{part_id}/eda")
def get_part_eda(
    part_id: UUID,
    db: DbSession,
    ws: CurrentWorkspace,
) -> Envelope[PartEdaOut | None]:
    """The part's EDA configuration, or `data: null` when it has none.

    Archived parts included — this is a read-only surface and the detail
    page still loads for them (BE2-016).
    """
    part = _get_part(db, ws.id, part_id, include_archived=True)
    config = eda_service.get_part_eda(db, ws=ws, part=part)
    return ok(_part_eda_out(db, ws, part, config) if config is not None else None)


def _part_eda_out(db, ws, part, config) -> PartEdaOut:
    """`PartEdaOut` plus the SM-009 `spice_binding`, as MCP reports it."""
    out = PartEdaOut.model_validate(config)
    out.spice_binding = spice_binding_read.binding_payload(
        db, ws=ws, config=config, part_id=part.id
    )
    out.spice_models = spice_models.spice_models_payload(
        db, ws=ws, part_id=part.id, config=config
    )
    refs = kicad_library.part_references(
        db, workspace_id=ws.id, part_ids=[part.id]
    ).get(part.id)
    for key, value in cad_defaults.resolution_payload(refs).items():
        setattr(out, key, value)
    # The footprint KiCad is given when it is hosted here (the part's own
    # or a package-mapped one); else the part's own row even if archived.
    footprint = refs.footprint if refs is not None else None
    if footprint is None and config.footprint_id is not None:
        footprint = db.execute(
            select(EdaFootprint).where(
                EdaFootprint.workspace_id == ws.id,
                EdaFootprint.id == config.footprint_id,
            )
        ).scalar_one_or_none()
    # Stored bytes only: no KiCad, no network (edaflow SM-019).
    node = model_placement.read_footprint(ws.id, footprint) if footprint else None
    if node is not None:
        out.courtyard_mm = model_fit.footprint_size(node)
        ext = storage.EXT_BY_KIND[storage.FOOTPRINT_KIND]
        out.footprint_file_url = (
            f"/api/eda/files/{ws.id}/{footprint.sha256}.{ext}"
            # `?name=` is capped at 120 chars by the file route.
            f"?name={quote(footprint.name[:100])}"
        )
    return out


@parts_router.put("/{part_id}/eda")
@limiter.limit(_CONFIG_RATE, key_func=workspace_key)
def put_part_eda(
    request: Request,
    part_id: UUID,
    payload: PartEdaIn,
    db: DbSession,
    ws: CurrentWorkspace,
    user: CurrentUser,
) -> Envelope[PartEdaOut]:
    """Replace the part's EDA configuration, creating it if absent.

    A full replacement, not a merge — an omitted field is written as its
    default. See `PartEdaIn`.

    A NEW symbol / footprint on a slot the part's parametric category
    supplies needs `override_reason` (422 `eda.override_reason_required`
    without one); the override is audited as `part_eda.cad_override`.
    """
    part = _get_part(db, ws.id, part_id)
    _check_cad_override(request, db, ws, user, part, payload)
    config = eda_service.upsert_part_eda(
        db, ws=ws, part=part, user_id=user.id, payload=payload
    )
    # Targets the PART, not the part_eda row: the config is deleted and
    # recreated freely, so its own id is ephemeral and a trail keyed on it
    # would fragment. The part id is what an auditor searches for.
    _audit(
        request,
        db,
        ws,
        user,
        action="part_eda.updated",
        target_type="part_eda",
        target_id=part.id,
        comment=_patch_comment(payload),
    )
    return ok(_part_eda_out(db, ws, part, config))


@parts_router.delete("/{part_id}/eda")
@limiter.limit(_CONFIG_RATE, key_func=workspace_key)
def delete_part_eda(
    request: Request,
    part_id: UUID,
    db: DbSession,
    ws: CurrentWorkspace,
    user: CurrentUser,
) -> Envelope[None]:
    part = _get_part(db, ws.id, part_id)
    eda_service.delete_part_eda(db, ws=ws, part=part)
    _audit(
        request,
        db,
        ws,
        user,
        action="part_eda.deleted",
        target_type="part_eda",
        target_id=part.id,
    )
    return ok(None, "deleted")
