"""Pydantic shapes for the object-code API.

`ObjectCodeIn` keeps `extra="forbid"` like every other input schema in
this codebase, so a typo'd field is a 422 rather than a silently ignored
key.
"""
from __future__ import annotations

import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, computed_field

from app.domain.codes.models import CodeEntityType, LabelKind
from app.domain.codes.service import BLANK_MINT_MAX, CodeState
from app.domain.printing.schemas import QueuedOut

__all__ = [
    "BlankBatchOut",
    "BlankBatchSummary",
    "BlankMintIn",
    "BlankPrintIn",
    "ObjectCodeIn",
    "ObjectCodeOut",
]

# Same bound as `/api/printing/print-codes`; row `i` is keyed `{key}:row{i}`.
_IDEMPOTENCY_KEY_MAX = 120


class ObjectCodeIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # `Literal` over the closed set: an unknown entity_type is a 422 with
    # the permitted values spelled out, before any DB work happens.
    entity_type: CodeEntityType
    entity_id: UUID


class ObjectCodeOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    code: str
    # Both null while the code is a blank sticker (`state == "unassigned"`).
    entity_type: str | None
    entity_id: UUID | None
    batch_id: UUID | None = None
    label_kind: str | None = None
    printed_at: datetime.datetime | None = None
    assigned_at: datetime.datetime | None = None

    @computed_field  # type: ignore[prop-decorator]
    @property
    def state(self) -> CodeState:
        return "unassigned" if self.entity_id is None else "assigned"


class BlankMintIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    count: int = Field(ge=1, le=BLANK_MINT_MAX)
    label_kind: LabelKind
    # `print: true` also queues the batch on the printer (admin+), on
    # `template_id` or — omitted — the label kind's roll template
    # (bag -> "Bag sticker 25x25", board -> "Board label 10x5, 6 across").
    print: bool = False
    template_id: UUID | None = None


class BlankPrintIn(BaseModel):
    """Re-print a batch. A fresh `idempotency_key` per click prints again;
    a retried request with the same key returns the jobs it queued."""

    model_config = ConfigDict(extra="forbid")

    template_id: UUID | None = None
    # Only the stickers nobody assigned yet — the leftovers of a roll.
    only_unassigned: bool = False
    idempotency_key: str | None = Field(
        default=None, min_length=1, max_length=_IDEMPOTENCY_KEY_MAX
    )


class BlankBatchOut(BaseModel):
    batch_id: UUID
    label_kind: str
    codes: list[ObjectCodeOut]
    # The queued rows when the mint asked for `print: true`; else null.
    print: QueuedOut | None = None


class BlankBatchSummary(BaseModel):
    batch_id: UUID
    label_kind: str | None
    total: int
    assigned: int
    printed: int
    created_at: datetime.datetime
    last_printed_at: datetime.datetime | None
