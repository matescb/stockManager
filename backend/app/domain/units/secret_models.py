"""Unit secrets — age ciphertext the server cannot read (ADR-0038, alembic 0101).

The server stores ASCII-armoured age files encrypted by the client to two
or more YubiKey recipients. It holds no key material and never decrypts.
``UnitSecret.ciphertext`` leaves the server through exactly one route,
``GET /api/units/{id}/secrets/{sid}/ciphertext`` (admin+, audited).
"""

from __future__ import annotations

import uuid
from typing import Literal, get_args

from sqlalchemy import CheckConstraint, Column, DateTime, ForeignKey, Index, String, Text, text
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import deferred

from app.core.time import utcnow
from app.domain._mixins import WorkspaceOwned
from app.infra.db import Base

SecretKind = Literal["mcu_key", "readout_key", "bootloader_key", "sim_pin", "sim_puk", "other"]
SECRET_KINDS: tuple[str, ...] = get_args(SecretKind)

AGE_ARMOR_HEADER = "-----BEGIN AGE ENCRYPTED FILE-----"
AGE_ARMOR_FOOTER = "-----END AGE ENCRYPTED FILE-----"
MAX_CIPHERTEXT_BYTES = 64 * 1024
MIN_RECIPIENTS = 2


class SecretRecipient(WorkspaceOwned, Base):
    """One age recipient (a YubiKey's public ``age1…`` string). Archived, not deleted."""

    __tablename__ = "secret_recipients"
    __table_args__ = (
        CheckConstraint("age_recipient LIKE 'age1%'", name="ck_secret_recipients_age_prefix"),
        Index(
            "uq_secret_recipients_ws_recipient_active",
            "workspace_id",
            "age_recipient",
            unique=True,
            postgresql_where=text("archived_at IS NULL"),
        ),
    )

    name = Column(String(200), nullable=False)
    age_recipient = Column(String(500), nullable=False)


class UnitSecret(Base):
    """One version of one secret. Content columns are immutable (DB trigger)."""

    __tablename__ = "unit_secrets"
    __table_args__ = (
        CheckConstraint(
            "kind IN (" + ", ".join(f"'{k}'" for k in SECRET_KINDS) + ")",
            name="ck_unit_secrets_kind",
        ),
        CheckConstraint(
            f"left(ciphertext, {len(AGE_ARMOR_HEADER)}) = '{AGE_ARMOR_HEADER}'",
            name="ck_unit_secrets_age_armor",
        ),
        CheckConstraint(
            f"octet_length(ciphertext) <= {MAX_CIPHERTEXT_BYTES}", name="ck_unit_secrets_size"
        ),
        CheckConstraint("superseded_by_id IS DISTINCT FROM id", name="ck_unit_secrets_not_self"),
        Index("ix_unit_secrets_ws_unit", "workspace_id", "unit_id"),
        Index(
            "uq_unit_secrets_current",
            "workspace_id",
            "unit_id",
            "kind",
            "label",
            unique=True,
            postgresql_where=text("superseded_at IS NULL"),
        ),
    )

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    workspace_id = Column(
        UUID(as_uuid=True), ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False
    )
    unit_id = Column(
        UUID(as_uuid=True), ForeignKey("units.id", ondelete="CASCADE"), nullable=False
    )
    kind = Column(String(20), nullable=False)
    label = Column(String(100), nullable=False, default="", server_default="")
    # Deferred: a metadata query never loads it. Only the ciphertext route reads it.
    ciphertext = deferred(Column(Text, nullable=False))
    created_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)
    created_by = Column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"))
    superseded_at = Column(DateTime(timezone=True), nullable=True)
    superseded_by_id = Column(
        UUID(as_uuid=True), ForeignKey("unit_secrets.id", ondelete="SET NULL")
    )


class UnitSecretRecipient(Base):
    """Which recipients one secret version was encrypted to (the client's claim)."""

    __tablename__ = "unit_secret_recipients"
    __table_args__ = (
        Index("ix_unit_secret_recipients_ws_recipient", "workspace_id", "recipient_id"),
    )

    workspace_id = Column(
        UUID(as_uuid=True), ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False
    )
    secret_id = Column(
        UUID(as_uuid=True),
        ForeignKey("unit_secrets.id", ondelete="CASCADE"),
        primary_key=True,
    )
    recipient_id = Column(
        UUID(as_uuid=True), ForeignKey("secret_recipients.id"), primary_key=True
    )
