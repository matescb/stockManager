"""ABCL snapshots — a frozen as-built configuration list per unit (ADR-0038).

``unit_abcl_snapshots`` holds the as-built configuration list of a unit
(usually a device) exactly as it was when a snapshot was taken — the
moment a device ships. ``version`` counts 1..n per unit; ``content`` is
the JSON built by ``domain/units/abcl.py::build``.

A snapshot is immutable, the way ``unit_events`` is: UPDATE is refused
except the users FK's ON DELETE SET NULL of ``created_by``; DELETE is
refused unless the owning unit or workspace row is already gone (the ON
DELETE CASCADE path).

Workspace FK trigger per ADR-0028 / migration 0090: ``unit_id`` must
resolve in the row's workspace on INSERT and on any UPDATE that changes
it (moot while UPDATE is refused, kept for the contract), else WS001.

Locks: a new, empty table — nothing to scan.
"""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "0102"
down_revision = "0101"
branch_labels = None
depends_on = None


_WS_TRIGGER_FN = """
CREATE OR REPLACE FUNCTION check_unit_abcl_snapshots_workspace_fks()
RETURNS trigger AS $$
BEGIN
  IF TG_OP = 'INSERT' OR NEW.unit_id IS DISTINCT FROM OLD.unit_id
     OR NEW.workspace_id IS DISTINCT FROM OLD.workspace_id THEN
    PERFORM 1 FROM units
     WHERE id = NEW.unit_id AND workspace_id = NEW.workspace_id;
    IF NOT FOUND THEN
      RAISE EXCEPTION 'unit_abcl_snapshots.unit_id (%) not in workspace (%)',
        NEW.unit_id, NEW.workspace_id USING ERRCODE = 'WS001';
    END IF;
  END IF;
  RETURN NEW;
END;
$$ LANGUAGE plpgsql;
"""

# The one legal UPDATE is the users FK's ON DELETE SET NULL on
# created_by (pg_trigger_depth() > 1: the RI action, not a direct UPDATE):
# it may go from a value to NULL, and nothing else may change.
_IMMUTABLE_FN = """
CREATE OR REPLACE FUNCTION unit_abcl_snapshots_immutable()
RETURNS trigger AS $$
BEGIN
  IF TG_OP = 'UPDATE' THEN
    IF pg_trigger_depth() > 1
       AND (to_jsonb(NEW) - 'created_by') = (to_jsonb(OLD) - 'created_by')
       AND NEW.created_by IS NULL THEN
      RETURN NEW;
    END IF;
    RAISE EXCEPTION 'unit_abcl_snapshots is immutable (UPDATE of %)', OLD.id
      USING ERRCODE = '23514';
  END IF;
  IF EXISTS (SELECT 1 FROM units WHERE id = OLD.unit_id)
     AND EXISTS (SELECT 1 FROM workspaces WHERE id = OLD.workspace_id) THEN
    RAISE EXCEPTION 'unit_abcl_snapshots is immutable (DELETE of %)', OLD.id
      USING ERRCODE = '23514';
  END IF;
  RETURN OLD;
END;
$$ LANGUAGE plpgsql;
"""


def upgrade() -> None:
    op.create_table(
        "unit_abcl_snapshots",
        sa.Column("id", sa.UUID(as_uuid=True), nullable=False),
        sa.Column("workspace_id", sa.UUID(as_uuid=True), nullable=False),
        sa.Column("unit_id", sa.UUID(as_uuid=True), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("content", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("reason", sa.String(length=500), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_by", sa.UUID(as_uuid=True), nullable=True),
        sa.CheckConstraint("version >= 1", name="ck_unit_abcl_snapshots_version"),
        sa.ForeignKeyConstraint(["workspace_id"], ["workspaces.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["unit_id"], ["units.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["created_by"], ["users.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("unit_id", "version", name="uq_unit_abcl_snapshots_unit_version"),
    )
    op.create_index(
        "ix_unit_abcl_snapshots_ws_unit", "unit_abcl_snapshots", ["workspace_id", "unit_id"]
    )
    op.execute(_WS_TRIGGER_FN)
    op.execute("""
    CREATE TRIGGER unit_abcl_snapshots_workspace_fk_check
      BEFORE INSERT OR UPDATE OF workspace_id, unit_id ON unit_abcl_snapshots
      FOR EACH ROW EXECUTE FUNCTION check_unit_abcl_snapshots_workspace_fks();
    """)
    op.execute(_IMMUTABLE_FN)
    op.execute("""
    CREATE TRIGGER unit_abcl_snapshots_immutable_check
      BEFORE UPDATE OR DELETE ON unit_abcl_snapshots
      FOR EACH ROW EXECUTE FUNCTION unit_abcl_snapshots_immutable();
    """)


def downgrade() -> None:
    op.execute(
        "DROP TRIGGER IF EXISTS unit_abcl_snapshots_immutable_check ON unit_abcl_snapshots;"
    )
    op.execute(
        "DROP TRIGGER IF EXISTS unit_abcl_snapshots_workspace_fk_check ON unit_abcl_snapshots;"
    )
    op.drop_table("unit_abcl_snapshots")
    op.execute("DROP FUNCTION IF EXISTS unit_abcl_snapshots_immutable();")
    op.execute("DROP FUNCTION IF EXISTS check_unit_abcl_snapshots_workspace_fks();")
