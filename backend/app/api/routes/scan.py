"""Scan lookup — `GET /api/scan/resolve`.

One question for a hand scanner used from any page: what does this scan
name? The logic and the precedence live in `domain/stock/scan_lookup.py`.

A GET on purpose: it reads and writes nothing (no audit row), so a viewer
may use it, and the bag label itself never travels — only its signature,
which the client computes.
"""
from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Query, Request

from app.core.deps import CurrentWorkspace, DbSession
from app.core.ratelimit import limiter, workspace_key
from app.core.responses import ok
from app.domain.stock import scan_lookup
from app.domain.stock.schemas import STICKER_SCAN_MAX_LENGTH, BagSignatureStr

router = APIRouter()


@router.get("/resolve")
@limiter.limit("240/minute", key_func=workspace_key)
def resolve_scan(
    request: Request,
    db: DbSession,
    ws: CurrentWorkspace,
    code: Annotated[str | None, Query(max_length=STICKER_SCAN_MAX_LENGTH)] = None,
    bag_signature: Annotated[BagSignatureStr | None, Query()] = None,
    mpn: Annotated[str | None, Query(max_length=200)] = None,
):
    return ok(
        scan_lookup.lookup_scan(
            db, workspace_id=ws.id, code=code, bag_signature=bag_signature, mpn=mpn
        )
    )
