"""A third credential slot for secondary providers (JLCPCB).

Revision ID: 0099
Revises: 0098

JLCPCB's open API signs every request with three values: an App ID, an
access key and a secret key. `workspace_provider_credentials` had two
slots (`api_key_encrypted`, `api_secret_encrypted`), which is all Mouser
(one key) and DigiKey (client id + secret) need.

Adds `api_extra_encrypted`, nullable Text holding Fernet ciphertext like
its two neighbours. NULL on every existing row, and Mouser and DigiKey
never write it. JLCPCB maps App ID -> api_key, access key -> api_secret,
secret key -> api_extra (`providers/jlcpcb.py`).

Locks: a nullable ADD COLUMN with no default is metadata-only, and the
table holds a handful of rows.
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "0099"
down_revision = "0098"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "workspace_provider_credentials",
        sa.Column("api_extra_encrypted", sa.Text(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("workspace_provider_credentials", "api_extra_encrypted")
