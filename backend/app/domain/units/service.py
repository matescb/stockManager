"""Units service — the event log is the truth, the unit columns its cache.

``record_event`` is the ONLY writer of the cached columns on ``units``
(``CACHE_FIELDS``). It validates the event, folds it into the cache with
the pure :func:`apply_event`, applies the stock rule, inserts the event
and writes the new cache — one transaction, the caller commits.
:func:`replay` folds the log from scratch with the same function, which is
how ``tests/test_units.py`` proves cache == log.

Stock rule (ADR-0038): a unit with a ``source_lot_id`` is counted by its
lot while it is in the owner's stock (:func:`in_owner_stock`). The
transition out of stock writes one -1 ledger row and the transition back
one +1 row, both through ``domain/stock/service.py``; nothing here builds
a ``StockEntry``.

Every query filters by workspace; ids arriving in a payload are resolved
against the workspace before they are stored.
"""

from __future__ import annotations

import datetime
import math
import uuid
from dataclasses import dataclass
from decimal import Decimal
from typing import Any
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from app.core.time import utcnow
from app.domain.builds.models import Build
from app.domain.codes import service as codes_service
from app.domain.codes.models import CODE_MAX_LENGTH, ObjectCode
from app.domain.lots.models import Lot
from app.domain.orders.models import OrderEntry
from app.domain.parts.models import Part
from app.domain.stock import service as stock_service
from app.domain.storage.models import StorageLocation
from app.domain.units import payloads
from app.domain.units.models import UNIT_STATES, Place, Unit, UnitEvent, UnitIdentifier
from app.domain.units.schemas import UnitIn
from app.domain.users.models import User
from app.domain.workspaces.models import Workspace

CACHE_FIELDS: tuple[str, ...] = (
    "state",
    "storage_location_id",
    "place_id",
    "parent_unit_id",
    "fw_version",
    "fw_image_sha256",
)
_ID_FIELDS = ("storage_location_id", "place_id", "parent_unit_id")
EMPTY_CACHE: dict[str, Any] = {f: None for f in CACHE_FIELDS}

# Containment chains deeper than this are refused rather than walked: a
# device holding a module holding a SIM is three; 32 is generous.
MAX_CONTAINMENT_DEPTH = 32


class UnitError(Exception):
    """A refused unit operation. ``code`` is an ``ErrorCodes`` value."""

    def __init__(self, status: int, code: str, message: str, **extra: Any) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.extra = extra


@dataclass(frozen=True)
class Actor:
    user_id: UUID | None
    token_id: UUID | None = None
    station: str | None = None


def _not_found(what: str) -> UnitError:
    return UnitError(404, f"{what}.not_found", f"{what} not found")


def _invalid(message: str) -> UnitError:
    return UnitError(422, "unit.invalid", message)


def _conflict(message: str, code: str = "unit.conflict", **extra: Any) -> UnitError:
    return UnitError(409, code, message, **extra)


# --- pure fold ---------------------------------------------------------------


def _uuid_or_none(value: Any) -> UUID | None:
    return None if value is None else UUID(str(value))


def apply_event(cache: dict[str, Any], kind: str, payload: dict[str, Any]) -> dict[str, Any]:
    """The cache after one event. Pure: returns a new dict.

    Kinds that carry no cached fact (test_result, modification, note,
    identifier_added, secret_added) return the cache unchanged.
    """
    out = dict(cache)
    if kind == "created":
        for field in CACHE_FIELDS:
            out[field] = payload.get(field)
    elif kind == "state_changed":
        out["state"] = payload["to"]
    elif kind == "fw_flashed" and payload.get("result", "ok") != "fail":
        # A failed flash is history, not state: the unit still runs
        # whatever it ran before.
        out["fw_version"] = payload.get("fw_version")
        out["fw_image_sha256"] = payload.get("fw_image_sha256")
    elif kind == "moved":
        out["storage_location_id"] = payload.get("storage_location_id")
        out["place_id"] = payload.get("place_id")
        out["parent_unit_id"] = None
    elif kind == "installed":
        out["parent_unit_id"] = payload["parent_unit_id"]
        out["storage_location_id"] = None
        out["place_id"] = None
    elif kind == "removed":
        out["parent_unit_id"] = None
        out["storage_location_id"] = payload.get("storage_location_id")
        out["place_id"] = payload.get("place_id")
    for field in _ID_FIELDS:
        out[field] = _uuid_or_none(out[field])
    return out


def in_owner_stock(cache: dict[str, Any]) -> bool:
    """Counted by its source lot: not contained, not at a place, not scrapped."""
    return (
        cache["parent_unit_id"] is None
        and cache["place_id"] is None
        and cache["state"] != "scrapped"
    )


def cache_of(unit: Unit) -> dict[str, Any]:
    return {field: getattr(unit, field) for field in CACHE_FIELDS}


# --- lookups -------------------------------------------------------------------


def get_unit(db: Session, *, workspace_id: UUID, unit_id: UUID) -> Unit:
    unit = db.execute(
        select(Unit).where(Unit.id == unit_id, Unit.workspace_id == workspace_id)
    ).scalar_one_or_none()
    if unit is None:
        raise _not_found("unit")
    return unit


def _require(db: Session, Model: type, row_id: UUID, workspace_id: UUID, what: str) -> Any:
    row = db.execute(
        select(Model).where(Model.id == row_id, Model.workspace_id == workspace_id)
    ).scalar_one_or_none()
    if row is None:
        raise _not_found(what)
    return row


def ancestors(db: Session, *, workspace_id: UUID, unit: Unit) -> list[Unit]:
    """The parent chain, nearest first. Every hop re-filters on the workspace."""
    chain: list[Unit] = []
    seen = {unit.id}
    current = unit
    while current.parent_unit_id is not None:
        if len(chain) >= MAX_CONTAINMENT_DEPTH:
            break
        parent = db.execute(
            select(Unit)
            .where(Unit.id == current.parent_unit_id, Unit.workspace_id == workspace_id)
            .execution_options(populate_existing=True)
        ).scalar_one_or_none()
        if parent is None or parent.id in seen:
            break
        chain.append(parent)
        seen.add(parent.id)
        current = parent
    return chain


def effective_whereabouts(db: Session, *, workspace_id: UUID, unit: Unit) -> dict[str, Any]:
    """Where the unit physically is: its own location, or its root parent's."""
    chain = ancestors(db, workspace_id=workspace_id, unit=unit)
    root = chain[-1] if chain else unit
    return {
        "storage_location_id": root.storage_location_id,
        "place_id": root.place_id,
        "via_parent_unit_ids": [u.id for u in chain],
    }


def _lock_containment(db: Session, *, workspace_id: UUID) -> None:
    """Serialise installs in a workspace (transaction-scoped advisory lock).

    Two installs touch different rows (A into B updates A, B into A
    updates B), so row locks alone let both cycle checks pass against
    the pre-install tree and commit A->B->A. Under this lock the second
    install walks the chain only after the first has committed.
    """
    db.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:k, 0))"),
        {"k": f"{workspace_id}:unit-containment"},
    )


def _check_no_cycle(db: Session, *, workspace_id: UUID, child: Unit, parent: Unit) -> None:
    if parent.id == child.id:
        raise _conflict("a unit cannot contain itself", code="unit.containment_cycle")
    chain = ancestors(db, workspace_id=workspace_id, unit=parent)
    if len(chain) >= MAX_CONTAINMENT_DEPTH:
        raise _conflict("containment too deep", code="unit.containment_cycle")
    if any(u.id == child.id for u in chain):
        raise _conflict(
            "installing would create a containment cycle", code="unit.containment_cycle"
        )


# --- payload validation ----------------------------------------------------------


def _validate_location(
    db: Session, workspace_id: UUID, payload: dict[str, Any], out: dict[str, Any]
) -> None:
    try:
        storage_id = _uuid_or_none(payload.get("storage_location_id"))
        place_id = _uuid_or_none(payload.get("place_id"))
    except (ValueError, TypeError) as exc:
        raise _invalid("storage_location_id / place_id must be a UUID") from exc
    if storage_id is not None and place_id is not None:
        raise _invalid("give at most one of storage_location_id, place_id")
    if storage_id is not None:
        storage = _require(db, StorageLocation, storage_id, workspace_id, "storage")
        if storage.archived_at is not None:
            raise _conflict("storage location is archived")
    if place_id is not None:
        place = _require(db, Place, place_id, workspace_id, "place")
        if place.archived_at is not None:
            raise _conflict("place is archived")
    out["storage_location_id"] = str(storage_id) if storage_id else None
    out["place_id"] = str(place_id) if place_id else None


def _validate_parent(
    db: Session, workspace_id: UUID, unit: Unit, parent_id: Any
) -> str:
    try:
        parent_uuid = UUID(str(parent_id))
    except ValueError as exc:
        raise _invalid("parent_unit_id must be a UUID") from exc
    # populate_existing: a parent already in this session's identity map
    # may predate a concurrent install that committed while we waited.
    parent = db.execute(
        select(Unit)
        .where(Unit.id == parent_uuid, Unit.workspace_id == workspace_id)
        .execution_options(populate_existing=True)
    ).scalar_one_or_none()
    if parent is None:
        raise _not_found("unit")
    if parent.archived_at is not None:
        raise _conflict("parent unit is archived")
    _check_no_cycle(db, workspace_id=workspace_id, child=unit, parent=parent)
    return str(parent.id)


def _bench(check: Any) -> dict[str, Any]:
    """Run a ``payloads`` check, mapping its errors onto UnitError."""
    try:
        return check()
    except payloads.PayloadError as exc:
        raise _invalid(str(exc)) from exc
    except payloads.AttachmentMissing as exc:
        raise UnitError(404, "attachment.not_found", str(exc)) from exc


def _validate_payload(
    db: Session, workspace_id: UUID, unit: Unit, kind: str, payload: dict[str, Any]
) -> dict[str, Any]:
    """Normalise ``payload`` for ``kind``; raise UnitError if it is not valid now."""
    out = dict(payload)
    if kind == "created":
        if out.get("state") not in UNIT_STATES:
            raise _invalid("unknown state")
        _validate_location(db, workspace_id, payload, out)
        parent_id = payload.get("parent_unit_id")
        out["parent_unit_id"] = (
            _validate_parent(db, workspace_id, unit, parent_id) if parent_id else None
        )
    elif kind == "state_changed":
        to = payload.get("to")
        if to not in UNIT_STATES:
            raise _invalid("payload.to must be a unit state")
        out["from"] = unit.state
    elif kind == "fw_flashed":
        out = _bench(lambda: payloads.check_fw_flashed(payload))
    elif kind == "test_result":
        out = _bench(
            lambda: payloads.check_test_result(
                db, workspace_id=workspace_id, unit_id=unit.id, payload=payload
            )
        )
    elif kind == "moved":
        if unit.parent_unit_id is not None:
            raise _conflict("unit is installed in a parent; remove it first")
        _validate_location(db, workspace_id, payload, out)
        if out["storage_location_id"] is None and out["place_id"] is None:
            raise _invalid("give exactly one of storage_location_id, place_id")
    elif kind == "installed":
        if unit.parent_unit_id is not None:
            raise _conflict("unit is already installed; remove it first")
        if not payload.get("parent_unit_id"):
            raise _invalid("payload.parent_unit_id is required")
        _lock_containment(db, workspace_id=workspace_id)
        out["parent_unit_id"] = _validate_parent(
            db, workspace_id, unit, payload["parent_unit_id"]
        )
    elif kind == "removed":
        if unit.parent_unit_id is None:
            raise _conflict("unit is not installed in a parent")
        out["parent_unit_id"] = str(unit.parent_unit_id)
        _validate_location(db, workspace_id, payload, out)
    return out


# --- the single writer -------------------------------------------------------------


def find_by_idempotency_key(
    db: Session, *, workspace_id: UUID, idempotency_key: str
) -> UnitEvent | None:
    return db.execute(
        select(UnitEvent).where(
            UnitEvent.workspace_id == workspace_id,
            UnitEvent.idempotency_key == idempotency_key,
        )
    ).scalar_one_or_none()


def _apply_stock_rule(
    db: Session,
    *,
    workspace_id: UUID,
    unit: Unit,
    before: dict[str, Any],
    after: dict[str, Any],
    actor: Actor,
) -> UUID | None:
    if unit.source_lot_id is None:
        return None
    was_in, now_in = in_owner_stock(before), in_owner_stock(after)
    if was_in == now_in:
        return None
    try:
        if was_in:
            entry = stock_service.unit_leaves_stock(
                db,
                workspace_id=workspace_id,
                user_id=actor.user_id,
                lot_id=unit.source_lot_id,
                preferred_storage_location_id=before["storage_location_id"],
                comments=f"unit {unit.id} left stock",
            )
        else:
            entry = stock_service.unit_returns_to_stock(
                db,
                workspace_id=workspace_id,
                user_id=actor.user_id,
                lot_id=unit.source_lot_id,
                storage_location_id=after["storage_location_id"],
                comments=f"unit {unit.id} returned to stock",
            )
    except stock_service.StockError as exc:
        raise _conflict(str(exc), code="unit.stock_rule") from exc
    return entry.id


def record_event(
    db: Session,
    *,
    workspace_id: UUID,
    unit: Unit,
    kind: str,
    payload: dict[str, Any] | None,
    actor: Actor,
    occurred_at: datetime.datetime | None = None,
    idempotency_key: str | None = None,
) -> tuple[UnitEvent, bool]:
    """Append one event and update the cache. Returns ``(event, replayed)``.

    ``replayed`` is True when ``idempotency_key`` already names an event in
    this workspace: that event is returned and nothing is written.
    """
    if unit.workspace_id != workspace_id:
        raise _not_found("unit")
    # Lock the row and re-read it before anything reads the cache: two
    # writers that both saw the unit in stock would each write a -1
    # (the stock advisory lock only orders the two ledger writes).
    db.refresh(unit, with_for_update=True)
    if idempotency_key:
        existing = find_by_idempotency_key(
            db, workspace_id=workspace_id, idempotency_key=idempotency_key
        )
        if existing is not None:
            if existing.unit_id != unit.id or existing.kind != kind:
                raise _conflict(
                    "idempotency_key already used for a different event",
                    code="unit.conflict",
                )
            return existing, True

    clean = _validate_payload(db, workspace_id, unit, kind, payload or {})
    before = EMPTY_CACHE if kind == "created" else cache_of(unit)
    after = apply_event(before, kind, clean)
    stock_entry_id = _apply_stock_rule(
        db, workspace_id=workspace_id, unit=unit, before=before, after=after, actor=actor
    )
    event = UnitEvent(
        id=uuid.uuid4(),
        workspace_id=workspace_id,
        unit_id=unit.id,
        kind=kind,
        payload=clean,
        occurred_at=occurred_at or utcnow(),
        recorded_at=utcnow(),
        actor_user_id=actor.user_id,
        actor_token_id=actor.token_id,
        station=actor.station,
        idempotency_key=idempotency_key,
        stock_entry_id=stock_entry_id,
    )
    db.add(event)
    for field in CACHE_FIELDS:
        setattr(unit, field, after[field])
    unit.updated_by = actor.user_id
    db.flush()
    return event, False


def list_events(db: Session, *, workspace_id: UUID, unit_id: UUID) -> list[UnitEvent]:
    return list(
        db.execute(
            select(UnitEvent)
            .where(UnitEvent.workspace_id == workspace_id, UnitEvent.unit_id == unit_id)
            .order_by(UnitEvent.seq)
        ).scalars()
    )


def replay(db: Session, *, workspace_id: UUID, unit_id: UUID) -> dict[str, Any]:
    """Fold the unit's whole log from nothing — what the cache must equal."""
    cache = dict(EMPTY_CACHE)
    for event in list_events(db, workspace_id=workspace_id, unit_id=unit_id):
        cache = apply_event(cache, event.kind, event.payload or {})
    return cache


# --- creation + identifiers ----------------------------------------------------------


def normalize_unit_code(raw: str) -> str:
    """Normalised Crockford code from a scanned label; UnitError 422 if not one."""
    code = codes_service.normalize_code(raw)
    if (
        len(code) < 4
        or len(code) > CODE_MAX_LENGTH
        or any(c not in codes_service.CROCKFORD_ALPHABET for c in code)
    ):
        raise _invalid("code must be Crockford base32 (4-16 characters)")
    return code


def assign_code_to_unit(
    db: Session, *, ws: Workspace, unit: Unit, code: str, user_id: UUID | None = None
) -> ObjectCode:
    """Bind a pre-printed sticker's (already-normalised) code to ``unit``.

    The sticker was minted blank (``POST /api/codes/blank``, Track B) and
    printed before anything owned it; this ASSIGNS that blank row through
    ``codes.service.assign`` — the one place a blank code gets an owner.
    A code that is not an unassigned blank of this workspace is refused:
    unknown here (never minted, or another workspace's) → 422
    ``unit.code_unknown``; already naming an object → 409
    ``unit.code_taken``. Every caller that binds a scanned label to a unit
    (``create_unit``, ``units/intake.py``) goes through here.
    """
    row = db.execute(
        select(ObjectCode).where(ObjectCode.workspace_id == ws.id, ObjectCode.code == code)
    ).scalar_one_or_none()
    if row is None:
        raise UnitError(
            422,
            "unit.code_unknown",
            "not a pre-printed sticker of this workspace",
            code_value=code,
        )
    if row.entity_id is not None:
        raise _conflict("code already assigned", code="unit.code_taken", code_value=code)
    user = db.get(User, user_id) if user_id is not None else None
    try:
        return codes_service.assign(
            db, ws=ws, code=code, entity_type="unit", entity_id=unit.id, user=user
        )
    except HTTPException as exc:
        # Lost a race for the same sticker (code.already_assigned).
        if exc.status_code == 409:
            raise _conflict(
                "code already assigned", code="unit.code_taken", code_value=code
            ) from None
        raise


def _claim_code(db: Session, *, ws: Workspace, unit: Unit, raw: str | None) -> ObjectCode:
    """Bind the pre-printed label's code to the unit, or mint one."""
    if raw is None:
        row, _created = codes_service.mint_or_get(
            db, ws=ws, entity_type="unit", entity_id=unit.id
        )
        return row
    return assign_code_to_unit(
        db, ws=ws, unit=unit, code=normalize_unit_code(raw), user_id=unit.created_by
    )


# --- lot capacity (the intake cap) ----------------------------------------------------


@dataclass(frozen=True)
class LotCapacity:
    """How many more pieces of a lot may become units.

    ``on_hand`` already excludes units that left stock (each wrote its -1),
    so only units still in the owner's stock are subtracted.
    """

    on_hand: Decimal
    units_in_stock: int
    units_total: int

    @property
    def available(self) -> int:
        # A unit is a whole board: round the exact on-hand Decimal down
        # explicitly (0.5 of a board is not a board), never via int().
        return max(0, math.floor(self.on_hand) - self.units_in_stock)


def lot_capacity(db: Session, *, workspace_id: UUID, lot: Lot) -> LotCapacity:
    if lot.part_id is None:
        raise _invalid("lot has no part")
    on_hand = stock_service.current_quantity(
        db, workspace_id=workspace_id, part_id=lot.part_id, lot_id=lot.id
    )
    base = select(func.count()).select_from(Unit).where(
        Unit.workspace_id == workspace_id, Unit.source_lot_id == lot.id
    )
    total = db.execute(base).scalar_one()
    in_stock = db.execute(
        base.where(
            Unit.parent_unit_id.is_(None),
            Unit.place_id.is_(None),
            Unit.state != "scrapped",
        )
    ).scalar_one()
    return LotCapacity(on_hand=on_hand, units_in_stock=in_stock, units_total=total)


def require_lot_capacity(
    db: Session, *, workspace_id: UUID, lot: Lot, requested: int
) -> LotCapacity:
    """Take the lot's stock lock, then refuse more units than it holds.

    The per-(workspace, part) advisory lock is the one every ledger write
    takes, so two concurrent intakes (or an intake racing a removal) count
    against the same on-hand figure one after the other.
    """
    if lot.part_id is None:
        raise _invalid("lot has no part")
    stock_service.lock_parts_for_stock_write(
        db, workspace_id=workspace_id, part_ids=[lot.part_id]
    )
    cap = lot_capacity(db, workspace_id=workspace_id, lot=lot)
    if requested > cap.available:
        raise _conflict(
            "more units than the lot holds un-individualised",
            code="unit.intake_exceeds_lot",
            requested=requested,
            available=cap.available,
        )
    return cap


def _validate_provenance(db: Session, workspace_id: UUID, data: UnitIn) -> None:
    part = _require(db, Part, data.part_id, workspace_id, "part")
    if data.source_lot_id is not None:
        lot = _require(db, Lot, data.source_lot_id, workspace_id, "lot")
        if lot.part_id != part.id:
            raise _invalid("source lot holds a different part")
    if data.source_order_entry_id is not None:
        _require(db, OrderEntry, data.source_order_entry_id, workspace_id, "order_entry")
    if data.source_build_id is not None:
        _require(db, Build, data.source_build_id, workspace_id, "build")


def create_unit(
    db: Session, *, ws: Workspace, data: UnitIn, actor: Actor
) -> tuple[Unit, bool]:
    """Create a unit + its code + its ``created`` event. Returns ``(unit, replayed)``."""
    if data.idempotency_key:
        existing = find_by_idempotency_key(
            db, workspace_id=ws.id, idempotency_key=data.idempotency_key
        )
        if existing is not None:
            if existing.kind != "created":
                raise _conflict("idempotency_key already used for a different event")
            return get_unit(db, workspace_id=ws.id, unit_id=existing.unit_id), True
    _validate_provenance(db, ws.id, data)
    if data.source_lot_id is not None:
        # Wherever the unit starts, it is one more labelled piece of the
        # lot: one starting out of stock writes its -1, but that piece
        # must not be one an in-stock unit already stands for.
        lot = _require(db, Lot, data.source_lot_id, ws.id, "lot")
        require_lot_capacity(db, workspace_id=ws.id, lot=lot, requested=1)
    unit = Unit(
        id=uuid.uuid4(),
        workspace_id=ws.id,
        part_id=data.part_id,
        kind=data.kind,
        hw_revision=data.hw_revision,
        state=data.state,
        source_lot_id=data.source_lot_id,
        source_order_entry_id=data.source_order_entry_id,
        source_build_id=data.source_build_id,
        note=data.note,
        created_by=actor.user_id,
        updated_by=actor.user_id,
    )
    db.add(unit)
    db.flush()
    code = _claim_code(db, ws=ws, unit=unit, raw=data.code)
    payload = {
        "state": data.state,
        "storage_location_id": data.storage_location_id,
        "place_id": data.place_id,
        "parent_unit_id": data.parent_unit_id,
        "fw_version": data.fw_version,
        "fw_image_sha256": data.fw_image_sha256.lower() if data.fw_image_sha256 else None,
        "part_id": str(data.part_id),
        "kind": data.kind,
        "hw_revision": data.hw_revision,
        "code": code.code,
        "source_lot_id": str(data.source_lot_id) if data.source_lot_id else None,
        "comment": data.comment,
    }
    record_event(
        db,
        workspace_id=ws.id,
        unit=unit,
        kind="created",
        payload=payload,
        actor=actor,
        occurred_at=data.occurred_at,
        idempotency_key=data.idempotency_key,
    )
    return unit, False


def add_identifier(
    db: Session,
    *,
    workspace_id: UUID,
    unit: Unit,
    kind: str,
    value: str,
    actor: Actor,
    occurred_at: datetime.datetime | None = None,
    idempotency_key: str | None = None,
) -> tuple[UnitIdentifier, bool]:
    value = value.strip()
    existing = db.execute(
        select(UnitIdentifier).where(
            UnitIdentifier.workspace_id == workspace_id,
            UnitIdentifier.kind == kind,
            UnitIdentifier.value == value,
        )
    ).scalar_one_or_none()
    if existing is not None:
        if existing.unit_id == unit.id:
            return existing, True
        raise _conflict(
            "identifier already belongs to another unit",
            code="unit.identifier_taken",
            unit_id=str(existing.unit_id),
        )
    row = UnitIdentifier(
        workspace_id=workspace_id,
        unit_id=unit.id,
        kind=kind,
        value=value,
        created_by=actor.user_id,
    )
    db.add(row)
    db.flush()
    record_event(
        db,
        workspace_id=workspace_id,
        unit=unit,
        kind="identifier_added",
        payload={"kind": kind, "value": value},
        actor=actor,
        occurred_at=occurred_at,
        idempotency_key=idempotency_key,
    )
    return row, False


def identifiers_for(db: Session, *, workspace_id: UUID, unit_id: UUID) -> list[UnitIdentifier]:
    return list(
        db.execute(
            select(UnitIdentifier)
            .where(
                UnitIdentifier.workspace_id == workspace_id,
                UnitIdentifier.unit_id == unit_id,
            )
            .order_by(UnitIdentifier.created_at, UnitIdentifier.kind)
        ).scalars()
    )


def children_of(db: Session, *, workspace_id: UUID, unit_id: UUID) -> list[Unit]:
    return list(
        db.execute(
            select(Unit)
            .where(Unit.workspace_id == workspace_id, Unit.parent_unit_id == unit_id)
            .order_by(Unit.created_at)
        ).scalars()
    )


def codes_for(db: Session, *, workspace_id: UUID, unit_ids: list[UUID]) -> dict[UUID, str]:
    if not unit_ids:
        return {}
    rows = db.execute(
        select(ObjectCode.entity_id, ObjectCode.code).where(
            ObjectCode.workspace_id == workspace_id,
            ObjectCode.entity_type == "unit",
            ObjectCode.entity_id.in_(unit_ids),
        )
    ).all()
    return {r.entity_id: r.code for r in rows}
