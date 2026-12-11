"""Units — individually tracked physical items (ADR-0038, alembic 0099).

``Unit.state`` / ``fw_*`` / ``storage_location_id`` / ``place_id`` /
``parent_unit_id`` are a CACHE of ``unit_events``. Exactly one function
writes them: ``domain/units/service.py::record_event``, in the same
transaction as the event row. ``tests/test_units.py`` replays the log and
compares.
"""

from __future__ import annotations

import uuid
from typing import Literal, get_args

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    Column,
    DateTime,
    ForeignKey,
    Identity,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID

from app.core.time import utcnow
from app.domain._mixins import WorkspaceOwned
from app.infra.db import Base

PlaceKind = Literal["customer", "site", "repair", "other"]
UnitKind = Literal["board", "device", "module", "sim", "other"]
UnitState = Literal[
    "received",
    "assembled",
    "flashed",
    "tested",
    "installed",
    "deployed",
    "returned",
    "repair",
    "scrapped",
]
IdentifierKind = Literal[
    "mcu_uid", "imei", "iccid", "imsi", "msisdn", "mac", "eui64", "vendor_serial", "other"
]
EventKind = Literal[
    "created",
    "state_changed",
    "fw_flashed",
    "test_result",
    "modification",
    "moved",
    "installed",
    "removed",
    "identifier_added",
    "secret_added",
    "note",
]

PLACE_KINDS: tuple[str, ...] = get_args(PlaceKind)
UNIT_KINDS: tuple[str, ...] = get_args(UnitKind)
UNIT_STATES: tuple[str, ...] = get_args(UnitState)
IDENTIFIER_KINDS: tuple[str, ...] = get_args(IdentifierKind)
EVENT_KINDS: tuple[str, ...] = get_args(EventKind)


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN (" + ", ".join(f"'{v}'" for v in values) + ")"


class Place(WorkspaceOwned, Base):
    """Whereabouts outside the owner's storage: a customer, a site, a repair shop."""

    __tablename__ = "places"
    __table_args__ = (
        CheckConstraint(_in("kind", PLACE_KINDS), name="ck_places_kind"),
        CheckConstraint("parent_place_id IS DISTINCT FROM id", name="ck_places_not_self"),
        Index(
            "uq_places_ws_name_active",
            "workspace_id",
            "name",
            unique=True,
            postgresql_where=text("archived_at IS NULL"),
        ),
    )

    name = Column(String(200), nullable=False)
    kind = Column(String(20), nullable=False)
    parent_place_id = Column(
        UUID(as_uuid=True), ForeignKey("places.id", ondelete="SET NULL"), nullable=True
    )
    note = Column(Text, nullable=True)


class Unit(WorkspaceOwned, Base):
    __tablename__ = "units"
    __table_args__ = (
        CheckConstraint(_in("kind", UNIT_KINDS), name="ck_units_kind"),
        CheckConstraint(_in("state", UNIT_STATES), name="ck_units_state"),
        CheckConstraint(
            "NOT (storage_location_id IS NOT NULL AND place_id IS NOT NULL)",
            name="ck_units_one_location",
        ),
        CheckConstraint(
            "parent_unit_id IS NULL OR (storage_location_id IS NULL AND place_id IS NULL)",
            name="ck_units_contained_has_no_location",
        ),
        CheckConstraint("parent_unit_id IS DISTINCT FROM id", name="ck_units_not_self"),
        Index("ix_units_ws_part", "workspace_id", "part_id"),
        Index("ix_units_ws_state", "workspace_id", "state"),
        Index("ix_units_ws_parent", "workspace_id", "parent_unit_id"),
        Index("ix_units_ws_place", "workspace_id", "place_id"),
        Index("ix_units_ws_storage", "workspace_id", "storage_location_id"),
        Index("ix_units_ws_source_lot", "workspace_id", "source_lot_id"),
    )

    # What it is. SET NULL (ADR-0028): a unit's history outlives its part.
    part_id = Column(UUID(as_uuid=True), ForeignKey("parts.id", ondelete="SET NULL"))
    kind = Column(String(20), nullable=False)
    hw_revision = Column(String(50), nullable=True)
    # Provenance — immutable after creation.
    source_lot_id = Column(UUID(as_uuid=True), ForeignKey("lots.id", ondelete="SET NULL"))
    source_order_entry_id = Column(
        UUID(as_uuid=True), ForeignKey("order_entries.id", ondelete="SET NULL")
    )
    source_build_id = Column(UUID(as_uuid=True), ForeignKey("builds.id", ondelete="SET NULL"))
    # --- cache of unit_events (record_event is the only writer) ---
    state = Column(String(20), nullable=False)
    storage_location_id = Column(
        UUID(as_uuid=True), ForeignKey("storage_locations.id", ondelete="SET NULL")
    )
    place_id = Column(UUID(as_uuid=True), ForeignKey("places.id", ondelete="SET NULL"))
    parent_unit_id = Column(UUID(as_uuid=True), ForeignKey("units.id", ondelete="SET NULL"))
    fw_version = Column(String(100), nullable=True)
    fw_image_sha256 = Column(String(64), nullable=True)
    # --- end cache ---
    note = Column(Text, nullable=True)


class UnitIdentifier(Base):
    __tablename__ = "unit_identifiers"
    __table_args__ = (
        CheckConstraint(_in("kind", IDENTIFIER_KINDS), name="ck_unit_identifiers_kind"),
        Index(
            "uq_unit_identifiers_ws_kind_value", "workspace_id", "kind", "value", unique=True
        ),
        Index("ix_unit_identifiers_ws_unit", "workspace_id", "unit_id"),
    )

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    workspace_id = Column(
        UUID(as_uuid=True), ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False
    )
    unit_id = Column(
        UUID(as_uuid=True), ForeignKey("units.id", ondelete="CASCADE"), nullable=False
    )
    kind = Column(String(20), nullable=False)
    value = Column(String(200), nullable=False)
    created_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)
    created_by = Column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"))


class UnitEvent(Base):
    """Append-only (alembic 0099 trigger refuses UPDATE and stray DELETE)."""

    __tablename__ = "unit_events"
    __table_args__ = (
        CheckConstraint(_in("kind", EVENT_KINDS), name="ck_unit_events_kind"),
        Index("ix_unit_events_ws_unit_seq", "workspace_id", "unit_id", "seq"),
        Index(
            "uq_unit_events_ws_idem",
            "workspace_id",
            "idempotency_key",
            unique=True,
            postgresql_where=text("idempotency_key IS NOT NULL"),
        ),
    )

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    # Replay order. Recording order, not occurred_at: a script may report
    # a backdated occurred_at, but the cache is the fold in recording order.
    seq = Column(BigInteger, Identity(always=True), nullable=False, unique=True)
    workspace_id = Column(
        UUID(as_uuid=True), ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False
    )
    unit_id = Column(
        UUID(as_uuid=True), ForeignKey("units.id", ondelete="CASCADE"), nullable=False
    )
    kind = Column(String(30), nullable=False)
    payload = Column(JSONB, nullable=False, default=dict, server_default=text("'{}'::jsonb"))
    occurred_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)
    recorded_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)
    actor_user_id = Column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"))
    actor_token_id = Column(
        UUID(as_uuid=True), ForeignKey("api_tokens.id", ondelete="SET NULL")
    )
    station = Column(String(100), nullable=True)
    idempotency_key = Column(String(200), nullable=True)
    # The ledger row the stock rule wrote for this event, if any.
    stock_entry_id = Column(
        UUID(as_uuid=True), ForeignKey("stock_entries.id", ondelete="SET NULL")
    )


class UnitAbclSnapshot(Base):
    """A frozen as-built configuration list (alembic 0102). Immutable:
    the trigger refuses UPDATE and any DELETE but the cascade."""

    __tablename__ = "unit_abcl_snapshots"
    __table_args__ = (
        CheckConstraint("version >= 1", name="ck_unit_abcl_snapshots_version"),
        UniqueConstraint("unit_id", "version", name="uq_unit_abcl_snapshots_unit_version"),
        Index("ix_unit_abcl_snapshots_ws_unit", "workspace_id", "unit_id"),
    )

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    workspace_id = Column(
        UUID(as_uuid=True), ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False
    )
    unit_id = Column(
        UUID(as_uuid=True), ForeignKey("units.id", ondelete="CASCADE"), nullable=False
    )
    version = Column(Integer, nullable=False)
    content = Column(JSONB, nullable=False)
    reason = Column(String(500), nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)
    created_by = Column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"))
