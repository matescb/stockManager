"""Add ``api_tokens.scope``: narrowly scoped "station" and "secrets" tokens (ADR-0038).

A flashing or test station runs unattended on a bench PC, so its
credential sits in a config file next to the flashing script. ``scope``
bounds what a leak of that file can do: a ``station`` token may only read
a unit by code and post unit events (``core/deps.py::station_route_allowed``);
everything else in the REST API and the whole MCP surface refuse it.

``secrets`` is the other direction: the only token scope that may fetch
or store unit-secret ciphertext (``sm-unit``), and it may do nothing else
(``core/deps.py::scope_route_allowed``). A ``full`` token, which is what
agents, MCP clients and scripts hold, is refused on those routes, so a
leaked general-purpose token cannot bulk-download the ciphertext.

Every existing row becomes ``full``, which is exactly what those tokens
could do before — the column changes nothing for them. The server default
keeps that true for any INSERT that does not name the column.
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "0103"
down_revision = "0102"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "api_tokens",
        sa.Column(
            "scope", sa.String(length=20), nullable=False, server_default=sa.text("'full'")
        ),
    )
    op.create_check_constraint(
        "ck_api_tokens_scope", "api_tokens", "scope IN ('full', 'station', 'secrets')"
    )
    # A station token must be able to write unit events, so it can never
    # be read-only as well; refusing the combination keeps the two gates
    # from contradicting each other.
    op.create_check_constraint(
        "ck_api_tokens_station_not_read_only",
        "api_tokens",
        "NOT (scope = 'station' AND read_only)",
    )


def downgrade() -> None:
    # A scoped token downgraded to an unscoped row would silently gain
    # the owner's whole API. Revoke them instead of widening them.
    op.execute(
        "UPDATE api_tokens SET revoked_at = now() "
        "WHERE scope <> 'full' AND revoked_at IS NULL"
    )
    op.drop_constraint("ck_api_tokens_station_not_read_only", "api_tokens", type_="check")
    op.drop_constraint("ck_api_tokens_scope", "api_tokens", type_="check")
    op.drop_column("api_tokens", "scope")
