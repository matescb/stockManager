"""Blank (unassigned) object codes: pre-printed stickers.

Revision ID: 0097
Revises: 0093

Stickers are printed BEFORE anything owns them — a roll of 25x25 mm bag
stickers or 10x5 mm board labels, each a QR / DataMatrix of a fresh code —
and bound to an object later, by scanning the sticker (box intake binds it
to the bag's lot). So a code row can now exist with no object:

* ``entity_type`` / ``entity_id`` become nullable, with
  ``ck_object_codes_entity_pair`` requiring both NULL or both set. The
  closed ``ck_object_codes_entity_type`` set stays (a NULL passes a CHECK).
  ``uq_object_codes_ws_entity`` stays too: Postgres treats NULLs as
  distinct, so any number of blank rows coexist, and an assigned row is
  still "one code per object, forever".
* ``batch_id`` (uuid, indexed with ``workspace_id``) groups the codes of
  one mint request — one print run.
* ``label_kind`` (``bag`` / ``board``) — which roll the batch is for.
* ``printed_at`` — set by the printing side.
* ``assigned_at`` / ``assigned_by`` — when and by whom a blank code was
  bound. ``assigned_by`` is ``users.id`` ON DELETE SET NULL, like every
  other actor column.

No new table, so no workspace trigger: ``assigned_by`` points at a user,
which is not workspace-scoped, and the entity is validated in code
(``assert_polymorphic_in_workspace``), as before.

Downgrade deletes the still-blank rows — the NOT NULL it restores cannot
hold them — and keeps every assigned code.
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "0097"
down_revision = "0093"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.alter_column("object_codes", "entity_type", existing_type=sa.String(40), nullable=True)
    op.alter_column("object_codes", "entity_id", existing_type=sa.UUID(), nullable=True)
    op.create_check_constraint(
        "ck_object_codes_entity_pair",
        "object_codes",
        "(entity_type IS NULL) = (entity_id IS NULL)",
    )
    op.add_column("object_codes", sa.Column("batch_id", sa.UUID(as_uuid=True), nullable=True))
    op.add_column("object_codes", sa.Column("label_kind", sa.String(length=32), nullable=True))
    op.add_column(
        "object_codes", sa.Column("printed_at", sa.DateTime(timezone=True), nullable=True)
    )
    op.add_column(
        "object_codes", sa.Column("assigned_at", sa.DateTime(timezone=True), nullable=True)
    )
    op.add_column(
        "object_codes", sa.Column("assigned_by", sa.UUID(as_uuid=True), nullable=True)
    )
    op.create_foreign_key(
        "object_codes_assigned_by_fkey",
        "object_codes",
        "users",
        ["assigned_by"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_index("ix_object_codes_ws_batch", "object_codes", ["workspace_id", "batch_id"])


def downgrade() -> None:
    op.drop_index("ix_object_codes_ws_batch", table_name="object_codes")
    op.drop_constraint("object_codes_assigned_by_fkey", "object_codes", type_="foreignkey")
    for column in ("assigned_by", "assigned_at", "printed_at", "label_kind", "batch_id"):
        op.drop_column("object_codes", column)
    op.drop_constraint("ck_object_codes_entity_pair", "object_codes", type_="check")
    op.execute("DELETE FROM object_codes WHERE entity_id IS NULL")
    op.alter_column("object_codes", "entity_id", existing_type=sa.UUID(), nullable=False)
    op.alter_column("object_codes", "entity_type", existing_type=sa.String(40), nullable=False)
