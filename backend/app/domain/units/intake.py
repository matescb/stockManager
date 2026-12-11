"""Units intake — individualising a received or built lot (ADR-0038).

``individualise_lot`` turns N pieces of a lot into N units, one per
pre-printed label code. It writes NO ledger row: the units stay in the
owner's stock, still counted by their lot, until one of them leaves
(``service.record_event`` applies the stock rule then).

The cap is :func:`service.require_lot_capacity`: the lot's on-hand
quantity minus the lot's units still in stock. A unit that already left
stock took its 1 off the on-hand figure, so it is not subtracted twice.

Each code is a pre-printed blank sticker (``POST /api/codes/blank``); the
unit is bound to it by ASSIGNING the blank row
(``service.assign_code_to_unit``). Retrying a batch is safe: a code already
bound to a unit OF THIS LOT is reported under ``existing`` and creates
nothing, so a dialog that lost its response can post the same list again.
A code bound to anything else (409) or never minted here (422) refuses the
whole batch.
"""

from __future__ import annotations

from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.domain.codes.models import ObjectCode
from app.domain.lots.models import Lot
from app.domain.parts.models import Part
from app.domain.stock.models import StockEntry
from app.domain.units import service as units
from app.domain.units.models import Unit
from app.domain.units.schemas import LotUnitsIn, UnitIn
from app.domain.workspaces.models import Workspace


@dataclass(frozen=True)
class IntakeResult:
    lot: Lot
    created: list[Unit]
    existing: list[Unit]
    capacity: units.LotCapacity


def get_lot(db: Session, *, workspace_id: UUID, lot_id: UUID) -> Lot:
    lot = db.execute(
        select(Lot).where(Lot.id == lot_id, Lot.workspace_id == workspace_id)
    ).scalar_one_or_none()
    if lot is None:
        raise units.UnitError(404, "lot.not_found", "lot not found")
    return lot


def lot_units(db: Session, *, workspace_id: UUID, lot_id: UUID) -> list[Unit]:
    return list(
        db.execute(
            select(Unit)
            .where(Unit.workspace_id == workspace_id, Unit.source_lot_id == lot_id)
            .order_by(Unit.created_at, Unit.id)
        ).scalars()
    )


def _normalise_codes(raw_codes: list[str]) -> list[str]:
    codes = [units.normalize_unit_code(raw) for raw in raw_codes]
    seen: set[str] = set()
    duplicates: list[str] = []
    for code in codes:
        if code in seen and code not in duplicates:
            duplicates.append(code)
        seen.add(code)
    if duplicates:
        raise units.UnitError(
            422, "unit.invalid", "a code appears more than once", duplicates=duplicates
        )
    return codes


def _split_known(
    db: Session, *, workspace_id: UUID, lot: Lot, codes: list[str]
) -> tuple[list[str], list[Unit]]:
    """``(blank_codes_to_assign, units_of_this_lot_already_holding_a_code)``.

    Every code must be a pre-printed sticker of this workspace: a blank row
    (assigned below), or one already bound to a unit OF THIS LOT (a retry).
    A code bound to anything else is 409 ``unit.code_taken`` (``taken``);
    a code this workspace never minted is 422 ``unit.code_unknown``
    (``unknown``). Either refuses the whole batch.
    """
    rows = db.execute(
        select(ObjectCode).where(
            ObjectCode.workspace_id == workspace_id, ObjectCode.code.in_(codes)
        )
    ).scalars()
    known = {row.code: row for row in rows}
    unit_ids = [r.entity_id for r in known.values() if r.entity_type == "unit"]
    by_id = {
        u.id: u
        for u in db.execute(
            select(Unit).where(Unit.workspace_id == workspace_id, Unit.id.in_(unit_ids))
        ).scalars()
    } if unit_ids else {}
    blank: list[str] = []
    existing: list[Unit] = []
    taken: list[str] = []
    unknown: list[str] = []
    for code in codes:
        row = known.get(code)
        if row is None:
            unknown.append(code)
            continue
        if row.entity_id is None:
            blank.append(code)
            continue
        unit = by_id.get(row.entity_id) if row.entity_type == "unit" else None
        if unit is not None and unit.source_lot_id == lot.id:
            existing.append(unit)
        else:
            taken.append(code)
    if taken:
        raise units.UnitError(
            409, "unit.code_taken", "code already assigned elsewhere", taken=taken
        )
    if unknown:
        raise units.UnitError(
            422,
            "unit.code_unknown",
            "not a pre-printed sticker of this workspace",
            unknown=unknown,
        )
    return blank, existing


def _default_storage(db: Session, *, workspace_id: UUID, lot: Lot) -> UUID | None:
    """The lot's bin when all of its on-hand stock sits in exactly one."""
    rows = db.execute(
        select(StockEntry.storage_location_id)
        .where(
            StockEntry.workspace_id == workspace_id,
            StockEntry.lot_id == lot.id,
            StockEntry.status == "on_hand",
        )
        .group_by(StockEntry.storage_location_id)
        .having(func.sum(StockEntry.quantity_delta) > 0)
    ).all()
    return rows[0][0] if len(rows) == 1 else None


def _source_order_entry(db: Session, *, workspace_id: UUID, lot: Lot) -> UUID | None:
    """The order line a purchase lot was received against (its receive row)."""
    return db.execute(
        select(StockEntry.order_entry_id)
        .where(
            StockEntry.workspace_id == workspace_id,
            StockEntry.lot_id == lot.id,
            StockEntry.operation_type == "receive",
            StockEntry.order_entry_id.is_not(None),
        )
        .limit(1)
    ).scalar_one_or_none()


def individualise_lot(
    db: Session, *, ws: Workspace, lot_id: UUID, data: LotUnitsIn, actor: units.Actor
) -> IntakeResult:
    """Create one unit per new code from ``lot``. All-or-nothing; caller commits."""
    lot = get_lot(db, workspace_id=ws.id, lot_id=lot_id)
    codes = _normalise_codes(data.codes)
    new_codes, existing = _split_known(db, workspace_id=ws.id, lot=lot, codes=codes)
    if not new_codes:
        cap = units.lot_capacity(db, workspace_id=ws.id, lot=lot)
        return IntakeResult(lot=lot, created=[], existing=existing, capacity=cap)

    units.require_lot_capacity(db, workspace_id=ws.id, lot=lot, requested=len(new_codes))
    storage_id = data.storage_location_id or _default_storage(
        db, workspace_id=ws.id, lot=lot
    )
    order_entry_id = _source_order_entry(db, workspace_id=ws.id, lot=lot)
    part = db.get(Part, lot.part_id)
    vendor_serial = (lot.serial_number or "").strip() if part and part.serialized else ""

    created: list[Unit] = []
    for code in new_codes:
        unit, _replayed = units.create_unit(
            db,
            ws=ws,
            data=UnitIn(
                part_id=lot.part_id,
                kind=data.kind,
                state=data.state,
                hw_revision=data.hw_revision,
                code=code,
                source_lot_id=lot.id,
                source_order_entry_id=order_entry_id,
                source_build_id=lot.source_build_id,
                storage_location_id=storage_id,
                note=data.note,
                occurred_at=data.occurred_at,
                station=data.station,
                comment=data.comment,
            ),
            actor=actor,
        )
        if vendor_serial:
            units.add_identifier(
                db,
                workspace_id=ws.id,
                unit=unit,
                kind="vendor_serial",
                value=vendor_serial,
                actor=actor,
                occurred_at=data.occurred_at,
            )
        created.append(unit)
    cap = units.lot_capacity(db, workspace_id=ws.id, lot=lot)
    return IntakeResult(lot=lot, created=created, existing=existing, capacity=cap)
