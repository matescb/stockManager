"""Printing operations — `/api/printing`.

  GET  /api/printing/media          loaded roll + queued jobs per media
  PUT  /api/printing/media          set / clear the loaded roll        (admin+)
  POST /api/printing/print-codes    queue a code list in rows          (admin+)
  POST /api/printing/sample-sheet   queue the DataMatrix variant row   (admin+)

The printer holds ONE roll at a time. `PUT /media` records which; the print
service then holds every job rendered for another roll (`queued`, reason
"waiting for media 10x5x6") until the setting matches. See
`app/domain/printing/media.py`.

Thin routes: the work is in `app/domain/printing/label_batch.py`. The two
POSTs only QUEUE (`kind='batch_blank'`, one job per row); the
`print-dispatch` cron job ships them, so a 100-row batch never holds the
request open. Every route here names no resource in its path, so the admin
check is a route-level dependency (see `routes/label_templates.py` on why
that matters for routes that do).
"""

from __future__ import annotations

from typing import Annotated
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Request, status
from pydantic import BaseModel, Field

from app.core.deps import CurrentUser, CurrentWorkspace, DbSession, require_role
from app.core.errors import ErrorCodes, raise_http
from app.core.ratelimit import limiter, workspace_key
from app.core.responses import Envelope, ok
from app.domain.printing import label_batch, label_render, template_service
from app.domain.printing.default_templates import BOARD_LABEL_NAME
from app.domain.printing.label_render import MAX_COLUMNS
from app.domain.printing.media import parse_media_key
from app.domain.printing.models import LabelTemplate, PrintJob

router = APIRouter()

_admin_gate = [Depends(require_role("admin"))]

_IDEMPOTENCY_KEY = Annotated[str, Field(min_length=1, max_length=120)]


class MediaIn(BaseModel):
    width_mm: float = Field(gt=0, le=500)
    height_mm: float = Field(gt=0, le=500)
    columns: int = Field(default=1, ge=1, le=MAX_COLUMNS)


class MediaPut(BaseModel):
    """`media: null` clears the setting (every job prints, as before)."""

    media: MediaIn | None


class MediaOut(BaseModel):
    width_mm: float
    height_mm: float
    columns: int
    key: str


class QueueRow(BaseModel):
    media: str | None
    queued: int
    held: bool


class MediaState(BaseModel):
    loaded: MediaOut | None
    queue: list[QueueRow]


class PrintCodesIn(BaseModel):
    template_id: UUID
    codes: list[str] = Field(min_length=1, max_length=label_batch.MAX_CODES_PER_BATCH)
    idempotency_key: _IDEMPOTENCY_KEY


class SampleSheetIn(BaseModel):
    """No `template_id` = this workspace's "Board label 10x5, 6 across"."""

    template_id: UUID | None = None
    code: str = Field(default=template_service.SAMPLE_CODE, min_length=1, max_length=32)
    idempotency_key: _IDEMPOTENCY_KEY | None = None


class QueuedJob(BaseModel):
    id: UUID
    status: str
    media: str | None
    # "waiting for media …" while held; NULL otherwise.
    error: str | None


class QueuedOut(BaseModel):
    rows: int
    jobs: list[QueuedJob]


def _request_id(request: Request) -> str | None:
    return getattr(request.state, "request_id", None)


def _media_state(db: DbSession, ws: CurrentWorkspace) -> MediaState:
    loaded: MediaOut | None = None
    if ws.loaded_label_media:
        width, height, columns = parse_media_key(ws.loaded_label_media)
        loaded = MediaOut(
            width_mm=width, height_mm=height, columns=columns, key=ws.loaded_label_media
        )
    queue = [QueueRow(**row) for row in label_batch.queue_summary(db, ws)]
    return MediaState(loaded=loaded, queue=queue)


def _queued_out(jobs: list[PrintJob]) -> QueuedOut:
    return QueuedOut(
        rows=len(jobs),
        jobs=[
            QueuedJob(id=job.id, status=job.status, media=job.media, error=job.error)
            for job in jobs
        ],
    )


def _bad_request(message: str) -> None:
    raise_http(status.HTTP_400_BAD_REQUEST, ErrorCodes.LABEL_TEMPLATE_INVALID, message)


@router.get("/media")
def get_media(db: DbSession, ws: CurrentWorkspace) -> Envelope[MediaState]:
    """The loaded roll (or null) and this workspace's queued jobs per media."""
    return ok(_media_state(db, ws))


@router.put("/media", dependencies=_admin_gate)
def put_media(
    request: Request,
    payload: MediaPut,
    db: DbSession,
    ws: CurrentWorkspace,
    user: CurrentUser,
) -> Envelope[MediaState]:
    """Record the roll now in the printer. Audited only when it changes."""
    media = payload.media
    label_batch.set_loaded_media(
        db,
        ws,
        user,
        None if media is None else (media.width_mm, media.height_mm, media.columns),
        request_id=_request_id(request),
    )
    return ok(_media_state(db, ws), message="updated")


@router.post(
    "/print-codes", status_code=status.HTTP_202_ACCEPTED, dependencies=_admin_gate
)
@limiter.limit("20/minute", key_func=workspace_key)
def print_codes(
    request: Request,
    payload: PrintCodesIn,
    db: DbSession,
    ws: CurrentWorkspace,
    user: CurrentUser,
) -> Envelope[QueuedOut]:
    """Queue `codes` on a template, `columns` labels per row.

    202: the jobs are queued, not printed — `print-dispatch` ships them, and
    holds them while another roll is loaded. A repeated `idempotency_key`
    returns the jobs it queued the first time.
    """
    template = template_service.get_template(db, ws=ws, template_id=payload.template_id)
    try:
        jobs = label_batch.print_codes(
            db,
            ws,
            template,
            payload.codes,
            user,
            payload.idempotency_key,
            request_id=_request_id(request),
        )
    except (label_batch.LabelBatchError, label_render.LabelRenderError) as exc:
        _bad_request(str(exc))
    return ok(_queued_out(jobs), message="queued")


def _sample_template(
    db: DbSession, ws: CurrentWorkspace, template_id: UUID | None
) -> LabelTemplate:
    if template_id is not None:
        return template_service.get_template(db, ws=ws, template_id=template_id)
    template = template_service.find_by_name(db, ws=ws, name=BOARD_LABEL_NAME)
    if template is None:
        raise_http(
            status.HTTP_404_NOT_FOUND,
            ErrorCodes.LABEL_TEMPLATE_NOT_FOUND,
            f"no {BOARD_LABEL_NAME!r} template; seed the defaults first",
        )
    return template


@router.post(
    "/sample-sheet", status_code=status.HTTP_202_ACCEPTED, dependencies=_admin_gate
)
@limiter.limit("10/minute", key_func=workspace_key)
def sample_sheet(
    request: Request,
    payload: SampleSheetIn,
    db: DbSession,
    ws: CurrentWorkspace,
    user: CurrentUser,
) -> Envelope[QueuedOut]:
    """Queue one row of DataMatrix variants of the same code (readability test)."""
    template = _sample_template(db, ws, payload.template_id)
    try:
        jobs = label_batch.queue_datamatrix_sample(
            db,
            ws,
            template,
            user,
            payload.code,
            payload.idempotency_key or f"dm-sample:{uuid4().hex}",
            request_id=_request_id(request),
        )
    except (label_batch.LabelBatchError, label_render.LabelRenderError) as exc:
        _bad_request(str(exc))
    return ok(_queued_out(jobs), message="queued")
