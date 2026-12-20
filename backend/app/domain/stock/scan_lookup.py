"""What a scan refers to, anywhere in the workspace. Read-only.

The box pages resolve a scan relative to one box
(`box_scan.resolve_scan`). A hand scanner used from any other page has no
box: it needs to know only *what the thing is* so the app can open it.
This is that question, answered once, in the order a wrong answer would
hurt least:

1. An object code — the app's own label, as the bare code or the label
   QR's `{APP_BASE_URL}/c/{code}` URL. A code is exact and minted by us, so
   it goes first. A blank sticker answers `blank_code`.
2. A distributor bag label seen before (`bag_signature`): the lot it went
   into, or its part when the bag predates per-bag lots.
3. An exact manufacturer part number.

A caller that cannot tell a bare code from an 8-character MPN sends the
same text as both `code` and `mpn`; the order above decides.

Every lookup filters on the workspace. Something that belongs to another
workspace reads as `unknown`, exactly like something that does not exist.
"""
from __future__ import annotations

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.domain._polymorphic_cleanup import polymorphic_parent_models
from app.domain.codes import service as codes_service
from app.domain.codes.models import ObjectCode
from app.domain.lots.models import Lot
from app.domain.parts.models import Part
from app.domain.parts.services.mpn_unique import active_part_by_mpn
from app.domain.parts.services.provider_cache import is_bag_label_code
from app.domain.stock import box_scan

_UNKNOWN: dict = {"kind": "unknown"}


def _part_summary(part: Part) -> dict:
    return {"id": str(part.id), "name": part.name, "mpn": part.mpn}


def _object_name(db: Session, workspace_id: UUID, entity_type: str, entity_id: UUID) -> str | None:
    model = dict(polymorphic_parent_models()).get(entity_type)
    if model is None:
        return None
    row = db.execute(
        select(model).where(model.id == entity_id, model.workspace_id == workspace_id)
    ).scalar_one_or_none()
    name = getattr(row, "name", None) if row is not None else None
    return str(name) if name else None


def _by_code(db: Session, workspace_id: UUID, raw: str | None) -> dict | None:
    code = codes_service.code_from_scan(raw or "")
    if code is None:
        return None
    row = db.execute(
        select(ObjectCode).where(ObjectCode.workspace_id == workspace_id, ObjectCode.code == code)
    ).scalar_one_or_none()
    if row is None:
        return None
    if row.entity_id is None or row.entity_type is None:
        return {"kind": "blank_code", "code": row.code, "label_kind": row.label_kind}
    return {
        "kind": "object",
        "code": row.code,
        "entity_type": row.entity_type,
        "entity_id": str(row.entity_id),
        "name": _object_name(db, workspace_id, row.entity_type, row.entity_id),
    }


def _by_bag(db: Session, workspace_id: UUID, signature: str | None) -> dict | None:
    known = box_scan.find_bag(db, workspace_id=workspace_id, signature=signature)
    if known is None:
        return None
    part = db.execute(
        select(Part).where(
            Part.id == known.part_id,
            Part.workspace_id == workspace_id,
            Part.archived_at.is_(None),
        )
    ).scalar_one_or_none()
    if part is None:
        return None
    lot = (
        db.execute(
            select(Lot).where(Lot.id == known.lot_id, Lot.workspace_id == workspace_id)
        ).scalar_one_or_none()
        if known.lot_id
        else None
    )
    target_type, target_id = ("lot", lot.id) if lot is not None else ("part", part.id)
    return {
        "kind": "bag",
        "entity_type": target_type,
        "entity_id": str(target_id),
        "name": part.name,
        "part": _part_summary(part),
        "lot_id": str(lot.id) if lot is not None else None,
        "lot_name": lot.name if lot is not None else None,
    }


def _by_mpn(db: Session, workspace_id: UUID, mpn: str | None) -> dict | None:
    text = (mpn or "").strip()
    if not text or is_bag_label_code(text):
        return None
    part = active_part_by_mpn(db, workspace_id=workspace_id, mpn=text)
    if part is None:
        return None
    return {
        "kind": "part",
        "entity_type": "part",
        "entity_id": str(part.id),
        "name": part.name,
        "part": _part_summary(part),
    }


def lookup_scan(
    db: Session,
    *,
    workspace_id: UUID,
    code: str | None = None,
    bag_signature: str | None = None,
    mpn: str | None = None,
) -> dict:
    """The first thing in the workspace this scan names, or `unknown`."""
    return (
        _by_code(db, workspace_id, code)
        or _by_bag(db, workspace_id, bag_signature)
        or _by_mpn(db, workspace_id, mpn)
        or _UNKNOWN
    )
