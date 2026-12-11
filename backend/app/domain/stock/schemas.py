from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

# Constrained type for bag_signature: must be a 64-char lowercase hex string
# (SHA-256 digest), or None.  The max_length=64 check that existed before is
# replaced by this stricter pattern so an adversarial or buggy client cannot
# persist an arbitrary alphanumeric blob that would corrupt rescan recognition.
BagSignatureStr = Annotated[
    str,
    StringConstraints(pattern=r"^[a-f0-9]{64}$"),
]


class PriceInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    mode: Literal["none", "per_component", "entire_lot"] = "none"
    unit_price: Decimal | None = None
    total_price: Decimal | None = None
    currency: str | None = None


class LotInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str | None = None
    comments: str | None = None
    expiration_date: str | None = None  # ISO date
    serial_number: str | None = None


class AddStockIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    part_id: UUID
    quantity: int = Field(gt=0)
    storage_location_id: UUID | None = None
    price: PriceInput | None = None
    lot: LotInput | None = None
    comments: str | None = None
    # Set by /parts/bulk-import-from-scan to record which physical bag
    # produced this entry (sha256 of the normalised raw bag code). Other
    # callers leave it None — the manual add-stock flow doesn't have a
    # bag identity.
    bag_signature: BagSignatureStr | None = None
    # Optional raw bag code — when supplied alongside bag_signature the
    # server recomputes the digest and rejects the request (422) if the
    # two disagree, protecting against a buggy or adversarial client.
    # When absent, bag_signature is accepted verbatim (back-compat).
    raw_bag_code: str | None = Field(default=None, max_length=4096)


class RemoveStockIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    part_id: UUID
    quantity: int = Field(gt=0)
    storage_location_id: UUID | None = None
    lot_id: UUID | None = None
    comments: str | None = None


class MoveStockIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    part_id: UUID
    source_storage_location_id: UUID | None = None
    source_lot_id: UUID | None = None
    destination_storage_location_id: UUID
    quantity: int = Field(gt=0)
    split_lot: bool = False
    comments: str | None = None


class AdjustStockIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    part_id: UUID
    storage_location_id: UUID | None = None
    lot_id: UUID | None = None
    actual_quantity: int = Field(ge=0)
    comments: str | None = None


class StockEntryOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    part_id: UUID | None
    lot_id: UUID | None
    storage_location_id: UUID | None
    quantity_delta: int
    status: str
    unit_price: Decimal | None
    currency: str | None
    operation_type: str
    comments: str | None
    occurred_at: datetime


class StockSummaryRow(BaseModel):
    part_id: UUID
    storage_location_id: UUID | None
    lot_id: UUID | None
    quantity: int
    unit_price: Decimal | None = None
    currency: str | None = None


# ---------------------------------------------------------------------------
# Box intake / box audit (phase 15). One scanned bag = one lot, so a box's
# contents are a list of (part, lot) buckets that can be checked bag by bag.
# ---------------------------------------------------------------------------


# A sticker scan is a bare 8-char code or `{APP_BASE_URL}/c/{code}`.
STICKER_SCAN_MAX_LENGTH = 512


class BoxScanResolveIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    mpn: str | None = Field(default=None, max_length=200)
    bag_signature: BagSignatureStr | None = None
    raw_bag_code: str | None = Field(default=None, max_length=4096)
    # Off for the audit page's first pass: a bag it does not know is
    # resolved again with the provider only when the operator keeps it.
    provider_lookup: bool = True
    # A scanned object-code sticker: the bare code or the label QR's
    # `{APP_BASE_URL}/c/{code}` URL. Takes precedence over mpn / signature.
    code: str | None = Field(default=None, max_length=STICKER_SCAN_MAX_LENGTH)


class BoxIntakeIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    part_id: UUID | None = None
    mpn: str | None = Field(default=None, max_length=200)
    quantity: int = Field(gt=0)
    bag_signature: BagSignatureStr | None = None
    raw_bag_code: str | None = Field(default=None, max_length=4096)
    lot_name: str | None = Field(default=None, max_length=200)
    lot_serial: str | None = Field(default=None, max_length=200)
    comments: str | None = Field(default=None, max_length=1000)
    # What to do when the scanned bag is already recorded in another box:
    # "move" relocates that lot here (the default — the bag was physically
    # moved), "add_new" records it as a fresh bag (it is a second bag
    # that happens to carry an identical label).
    on_existing: Literal["move", "add_new"] = "move"
    # The bag's identity is a pre-printed blank sticker instead of a
    # distributor label (bare code or its scan URL). A blank one is bound to
    # the new lot; one already bound to a lot finds that bag. `on_existing`
    # does not apply: a sticker names exactly one bag.
    code: str | None = Field(default=None, max_length=STICKER_SCAN_MAX_LENGTH)
    # The caller is ASSIGNING a blank sticker ("Assign this sticker" page):
    # a sticker that already names a bag is then a 409, never a found bag
    # moved and recounted on the strength of a form meant for a new one.
    expect_blank: bool = False

    @model_validator(mode="after")
    def _one_bag_identity(self) -> "BoxIntakeIn":
        if self.code and (self.bag_signature or self.raw_bag_code):
            raise ValueError("give either code or bag_signature/raw_bag_code, not both")
        if self.expect_blank and not self.code:
            raise ValueError("expect_blank needs code")
        return self


class BoxAuditLine(BaseModel):
    model_config = ConfigDict(extra="forbid")

    part_id: UUID
    lot_id: UUID | None = None
    action: Literal["count", "write_off", "move"]
    actual_quantity: int | None = Field(default=None, ge=0)
    to_storage_location_id: UUID | None = None


class BoxAuditIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    lines: list[BoxAuditLine] = Field(min_length=1, max_length=1000)
    comments: str | None = Field(default=None, max_length=500)
