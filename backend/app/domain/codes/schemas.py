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

__all__ = ["BlankBatchOut", "BlankMintIn", "ObjectCodeIn", "ObjectCodeOut"]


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


class BlankBatchOut(BaseModel):
    batch_id: UUID
    label_kind: str
    codes: list[ObjectCodeOut]
