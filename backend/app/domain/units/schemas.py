"""Request schemas for /api/places and /api/units (ADR-0038)."""

from __future__ import annotations

import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.domain.units.models import IdentifierKind, PlaceKind, UnitKind, UnitState
from app.domain.units.secret_models import MAX_CIPHERTEXT_BYTES, SecretKind

# Event kinds a client may post to /api/units/{id}/events. ``created`` is
# written by unit creation, ``identifier_added`` by /identifiers (it needs
# the identifier row too) and ``secret_added`` by the secrets endpoint.
PostableEventKind = Literal[
    "state_changed",
    "fw_flashed",
    "test_result",
    "modification",
    "moved",
    "installed",
    "removed",
    "note",
]

_SHA256_PATTERN = r"^[0-9a-fA-F]{64}$"


class PlaceIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=200)
    kind: PlaceKind
    parent_place_id: UUID | None = None
    note: str | None = None


class PlacePatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, min_length=1, max_length=200)
    kind: PlaceKind | None = None
    parent_place_id: UUID | None = None
    note: str | None = None


class _EventMeta(BaseModel):
    """Who/when/where fields every event-writing request may carry."""

    model_config = ConfigDict(extra="forbid")

    occurred_at: datetime.datetime | None = None
    station: str | None = Field(default=None, max_length=100)
    idempotency_key: str | None = Field(default=None, min_length=1, max_length=200)
    comment: str | None = Field(default=None, max_length=2000)


class UnitIn(_EventMeta):
    part_id: UUID
    kind: UnitKind
    state: UnitState = "received"
    hw_revision: str | None = Field(default=None, max_length=50)
    # The pre-printed label's code. Omitted → stockManager mints one.
    code: str | None = Field(default=None, min_length=4, max_length=16)
    source_lot_id: UUID | None = None
    source_order_entry_id: UUID | None = None
    source_build_id: UUID | None = None
    storage_location_id: UUID | None = None
    place_id: UUID | None = None
    parent_unit_id: UUID | None = None
    fw_version: str | None = Field(default=None, max_length=100)
    fw_image_sha256: str | None = Field(default=None, pattern=_SHA256_PATTERN)
    note: str | None = None

    @model_validator(mode="after")
    def _one_whereabouts(self) -> UnitIn:
        given = [
            x
            for x in (self.storage_location_id, self.place_id, self.parent_unit_id)
            if x is not None
        ]
        if len(given) > 1:
            raise ValueError(
                "give at most one of storage_location_id, place_id, parent_unit_id"
            )
        return self


class UnitPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    note: str | None = None
    hw_revision: str | None = Field(default=None, max_length=50)


class UnitEventIn(_EventMeta):
    kind: PostableEventKind
    payload: dict[str, Any] = Field(default_factory=dict)


class MoveIn(_EventMeta):
    storage_location_id: UUID | None = None
    place_id: UUID | None = None

    @model_validator(mode="after")
    def _exactly_one(self) -> MoveIn:
        if (self.storage_location_id is None) == (self.place_id is None):
            raise ValueError("give exactly one of storage_location_id, place_id")
        return self


class StateIn(_EventMeta):
    state: UnitState


class InstallIn(_EventMeta):
    child_unit_id: UUID


class RemoveIn(_EventMeta):
    child_unit_id: UUID
    # Where the removed child goes. Neither → the owner's stock, unlocated.
    storage_location_id: UUID | None = None
    place_id: UUID | None = None

    @model_validator(mode="after")
    def _at_most_one(self) -> RemoveIn:
        if self.storage_location_id is not None and self.place_id is not None:
            raise ValueError("give at most one of storage_location_id, place_id")
        return self


class IdentifierIn(_EventMeta):
    kind: IdentifierKind
    value: str = Field(min_length=1, max_length=200)


# --- secrets (alembic 0101) ---------------------------------------------------------


class SecretRecipientIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=200)
    age_recipient: str = Field(min_length=1, max_length=500)


class SecretIn(BaseModel):
    """A client-encrypted age file. The service checks its shape and size
    (64 KiB, answered 413); the outer bound here only stops a runaway body."""

    model_config = ConfigDict(extra="forbid")

    kind: SecretKind
    # ``null`` and "" are the same label (the CLI sends ``null`` when unset).
    label: str | None = Field(default=None, max_length=100)
    ciphertext: str = Field(min_length=1, max_length=4 * MAX_CIPHERTEXT_BYTES)
    recipient_ids: list[UUID] = Field(max_length=32)
    station: str | None = Field(default=None, max_length=100)
# How many labels one intake request may carry. A JLC panel order is tens
# of boards; 500 bounds the request without getting in the way.
MAX_INTAKE_CODES = 500


class LotUnitsIn(_EventMeta):
    """POST /api/lots/{lot_id}/units — individualise pieces of a lot."""

    codes: list[str] = Field(min_length=1, max_length=MAX_INTAKE_CODES)
    kind: UnitKind = "board"
    state: UnitState = "received"
    hw_revision: str | None = Field(default=None, max_length=50)
    # Omitted → the lot's bin when all of its stock sits in one.
    storage_location_id: UUID | None = None
    note: str | None = None
    # A batch has no single idempotency key: retrying the same codes is
    # already safe (codes already bound to this lot's units are skipped).
    idempotency_key: None = None
