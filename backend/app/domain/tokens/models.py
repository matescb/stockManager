from __future__ import annotations

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Column,
    DateTime,
    ForeignKey,
    Index,
    String,
    text,
)
from sqlalchemy.dialects.postgresql import UUID

from app.domain._mixins import WorkspaceOwned
from app.infra.db import Base


class ApiToken(WorkspaceOwned, Base):
    """A personal access token: non-cookie auth for KiCad and agents.

    The token acts AS `user_id` inside `workspace_id` — it carries no
    privileges of its own. The membership row still decides what the
    request may do, so a viewer's token cannot write even when
    `read_only` is false.

    `token_hmac` is HMAC-SHA256(secret, SESSION_SECRET); the plaintext
    is returned exactly once at mint and never stored. See
    `service.py` for the composite `smk_{id}.{secret}` format and
    `docs/adr/0029-api-tokens-and-csrf-exemption.md` for why the id
    travels in the plaintext.
    """

    __tablename__ = "api_tokens"
    __table_args__ = (
        # Matches what the listings actually do: `list_own` filters
        # (workspace_id, user_id) and orders by created_at desc; the admin
        # `list_workspace` uses the workspace_id prefix and the same order.
        # `revoked_at` is deliberately NOT in here — nothing filters on it
        # (a revoked token still has to appear in the UI, greyed out), so
        # an index on it would only cost write throughput.
        Index(
            "ix_api_tokens_ws_user_created",
            "workspace_id",
            "user_id",
            "created_at",
        ),
        CheckConstraint(
            "scope IN ('full', 'station', 'secrets')", name="ck_api_tokens_scope"
        ),
        CheckConstraint(
            "NOT (scope = 'station' AND read_only)",
            name="ck_api_tokens_station_not_read_only",
        ),
    )

    # CASCADE: a deleted user's tokens must not outlive them. There is no
    # SET NULL option here — a token with no owner has no role to resolve.
    user_id = Column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    label = Column(String(120), nullable=False)
    # Hex digest — String(64) is exactly SHA-256's hex width.
    token_hmac = Column(String(64), nullable=False)
    # Read-only tokens refuse every non-GET/HEAD/OPTIONS request. They are
    # what the KiCad HTTP library and the PCM repository (phases 5/6) hand
    # out, since those protocols put the token somewhere leaky (a config
    # file, a URL path).
    read_only = Column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    # `full` acts as the owner across the whole API and MCP (subject to
    # `read_only` and the owner's role). `station` is a flashing / test
    # bench credential: it may only read a unit by code and post unit
    # events — `core/deps.py::station_route_allowed` is the allow-list,
    # and MCP refuses it outright. Migration 0103, ADR-0038.
    scope = Column(
        String(20), nullable=False, default="full", server_default=text("'full'")
    )
    expires_at = Column(DateTime(timezone=True), nullable=True)
    revoked_at = Column(DateTime(timezone=True), nullable=True)
    # Best-effort telemetry, written outside the auth decision — a failure
    # here never fails authentication.
    last_used_at = Column(DateTime(timezone=True), nullable=True)
    last_used_ip = Column(String(64), nullable=True)
