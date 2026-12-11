"""Box intake with a pre-printed blank sticker as the bag's identity.

A bag with no distributor label gets a blank object-code sticker (minted
by ``codes.service.mint_blank`` and printed ahead of time). Scanned in
box intake — the bare code or the label QR's ``{APP_BASE_URL}/c/{code}``
URL — it is the bag identity in place of ``bag_signature``:

* a **blank** sticker: the operator gives the part and the count; the
  result is ONE new lot in the box, and the sticker is bound to that lot
  (``codes.service.assign`` — once, forever);
* a sticker **bound to a lot**: that bag is found ("found bag"), moved
  into this box if it sits elsewhere, and recounted — or refilled in
  place when its stock is all gone;
* a sticker bound to anything else is not a bag (422).

``box_scan`` dispatches here when the request carries ``code``. Quantity
writes go through ``domain/stock/service.py``, as everywhere else.
"""
from __future__ import annotations

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.errors import ErrorCodes
from app.domain.codes import service as codes_service
from app.domain.codes.models import ObjectCode
from app.domain.lots.models import Lot
from app.domain.stock.box_scan import (
    INTAKE_COMMENT,
    BoxScanError,
    KnownBag,
    Lookup,
    _bag_info,
    _move_known_bag_here,
    _part_for_intake,
    _part_summary,
    _resolved,
    _usable_part,
)
from app.domain.stock.schemas import AddStockIn, AdjustStockIn, BoxIntakeIn, LotInput
from app.domain.stock.service import add_stock, adjust_stock
from app.domain.storage.models import StorageLocation
from app.domain.users.models import User
from app.domain.workspaces.models import Workspace


def _sticker_row(db: Session, *, workspace_id: UUID, raw: str) -> ObjectCode | None:
    """The workspace's code row a scanned sticker names, or None —
    unknown, foreign-workspace and not-a-code alike."""
    code = codes_service.code_from_scan(raw)
    if code is None:
        return None
    return db.execute(
        select(ObjectCode).where(
            ObjectCode.workspace_id == workspace_id, ObjectCode.code == code
        )
    ).scalar_one_or_none()


def _code_summary(row: ObjectCode) -> dict:
    return {
        "code": row.code,
        "state": codes_service.code_state(row),
        "label_kind": row.label_kind,
        "entity_type": row.entity_type,
        "entity_id": str(row.entity_id) if row.entity_id else None,
    }


def _sticker_lot(db: Session, *, workspace_id: UUID, row: ObjectCode) -> Lot | None:
    if row.entity_type != "lot" or row.entity_id is None:
        return None
    lot = db.get(Lot, row.entity_id)
    return lot if lot is not None and lot.workspace_id == workspace_id else None


def resolve_sticker(
    db: Session, *, workspace_id: UUID, storage: StorageLocation, raw: str
) -> dict:
    """status: blank_code | bag_here | bag_elsewhere | existing_part |
    code_not_bag | not_found."""
    row = _sticker_row(db, workspace_id=workspace_id, raw=raw)
    if row is None:
        return _resolved("not_found")
    code = _code_summary(row)
    if row.entity_id is None:
        return _resolved("blank_code", code=code)
    if row.entity_type == "part":
        part = _usable_part(db, workspace_id, row.entity_id)
        return _resolved("existing_part" if part else "not_found", part=part, code=code)
    lot = _sticker_lot(db, workspace_id=workspace_id, row=row)
    if lot is None:
        return _resolved("code_not_bag", code=code)
    part = _usable_part(db, workspace_id, lot.part_id)
    info = _bag_info(db, workspace_id=workspace_id, lot_id=lot.id, here=storage.id)
    if info is None:
        # The bag is empty everywhere: intake refills this same lot.
        return _resolved("existing_part", part=part, code=code)
    return _resolved(
        "bag_here" if info["here"] else "bag_elsewhere", part=part, bag=info, code=code
    )


def _refill_sticker_lot(
    db: Session,
    *,
    workspace_id: UUID,
    user_id: UUID | None,
    storage: StorageLocation,
    lot: Lot,
    quantity: int,
) -> dict:
    """A stickered bag whose stock is all gone comes back: same lot, new
    count, in this box. The sticker still names it."""
    part = _usable_part(db, workspace_id, lot.part_id)
    if part is None:
        raise BoxScanError(
            ErrorCodes.BOX_SCAN_NO_PART,
            "the part this bag was recorded for is archived or deleted",
            status=422,
        )
    adjust_stock(
        db,
        workspace_id=workspace_id,
        user_id=user_id,
        payload=AdjustStockIn(
            part_id=part.id,
            storage_location_id=storage.id,
            lot_id=lot.id,
            actual_quantity=quantity,
            comments=INTAKE_COMMENT,
        ),
    )
    return {
        "status": "added",
        "part": _part_summary(part),
        "part_created": False,
        "lot_id": str(lot.id),
        "quantity": quantity,
        "moved_from": [],
    }


def _intake_blank_sticker(
    db: Session,
    *,
    workspace_id: UUID,
    user_id: UUID | None,
    storage: StorageLocation,
    payload: BoxIntakeIn,
    row: ObjectCode,
    lookup: Lookup | None,
    provider_name: str | None,
) -> dict:
    """A new bag identified by a blank sticker: one lot, bound to the code.

    The assign runs after the lot exists and raises 409 if another intake
    bound the sticker first; the route's transaction then rolls the lot back.
    """
    part, created = _part_for_intake(
        db, workspace_id=workspace_id, user_id=user_id, payload=payload,
        known=None, lookup=lookup, provider_name=provider_name,
    )
    lot_name = (payload.lot_name or "").strip() or f"Bag {row.code}"
    entry = add_stock(
        db,
        workspace_id=workspace_id,
        user_id=user_id,
        payload=AddStockIn(
            part_id=part.id,
            quantity=payload.quantity,
            storage_location_id=storage.id,
            lot=LotInput(name=lot_name, serial_number=payload.lot_serial or None),
            comments=payload.comments or INTAKE_COMMENT,
        ),
    )
    codes_service.assign(
        db,
        ws=db.get(Workspace, workspace_id),
        code=row.code,
        entity_type="lot",
        entity_id=entry.lot_id,
        user=db.get(User, user_id) if user_id else None,
    )
    return {
        "status": "added",
        "part": _part_summary(part),
        "part_created": created,
        "lot_id": str(entry.lot_id),
        "quantity": payload.quantity,
        "moved_from": [],
    }


def _refuse_other_part(
    db: Session, *, workspace_id: UUID, payload: BoxIntakeIn, lot: Lot
) -> None:
    """A bound sticker names ONE bag of one part. A request naming another
    part is about some other bag: 409, nothing written — never a found bag
    moved and recounted while the named part is silently dropped."""
    if payload.part_id is not None:
        mismatch = payload.part_id != lot.part_id
    elif (payload.mpn or "").strip():
        part = _usable_part(db, workspace_id, lot.part_id)
        recorded = (part.mpn or "") if part is not None else ""
        mismatch = recorded.strip().casefold() != payload.mpn.strip().casefold()
    else:
        return
    if mismatch:
        raise BoxScanError(
            ErrorCodes.CODE_ALREADY_ASSIGNED,
            "this sticker already names a bag of another part",
            status=409,
            entity_type="lot",
            entity_id=str(lot.id),
        )


def intake_sticker(
    db: Session,
    *,
    workspace_id: UUID,
    user_id: UUID | None,
    storage: StorageLocation,
    payload: BoxIntakeIn,
    lookup: Lookup | None,
    provider_name: str | None,
) -> dict:
    row = _sticker_row(db, workspace_id=workspace_id, raw=payload.code or "")
    if row is None:
        raise BoxScanError(ErrorCodes.CODE_NOT_FOUND, "code not found", status=404)
    if row.entity_id is None:
        result = _intake_blank_sticker(
            db, workspace_id=workspace_id, user_id=user_id, storage=storage,
            payload=payload, row=row, lookup=lookup, provider_name=provider_name,
        )
        return {**result, "code": row.code}
    if payload.expect_blank:
        raise BoxScanError(
            ErrorCodes.CODE_ALREADY_ASSIGNED,
            "this sticker is already assigned",
            status=409,
            entity_type=row.entity_type,
            entity_id=str(row.entity_id),
        )
    lot = _sticker_lot(db, workspace_id=workspace_id, row=row)
    if lot is None:
        raise BoxScanError(
            ErrorCodes.BOX_SCAN_CODE_NOT_BAG,
            f"this code names a {row.entity_type}, not a bag",
            status=422,
            entity_type=row.entity_type,
        )
    _refuse_other_part(db, workspace_id=workspace_id, payload=payload, lot=lot)
    known = KnownBag(part_id=lot.part_id, lot_id=lot.id)
    result = _move_known_bag_here(
        db, workspace_id=workspace_id, user_id=user_id, storage=storage,
        known=known, quantity=payload.quantity,
    )
    if result is None:
        result = _refill_sticker_lot(
            db, workspace_id=workspace_id, user_id=user_id, storage=storage,
            lot=lot, quantity=payload.quantity,
        )
    return {**result, "code": row.code}
