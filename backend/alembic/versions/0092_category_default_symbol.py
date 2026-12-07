"""Hosted category default symbol: `part_categories.default_symbol_id`.

Revision ID: 0092
Revises: 0091

Parametric CAD, phase 1. A category could already name a default symbol,
but only as text (`default_symbol_ref`, a `LibNick:Entry` in the user's
local KiCad libraries). This adds the hosted alternative: an FK to a
symbol this workspace hosts, so that editing the canonical `C` symbol in
stockManager changes every capacitor that inherits it.

`kicad_library.py` resolves it after the part's own symbol and before
the text default, walking up the category tree (nearest category that
says anything wins) — see ADR-0037.

**`ON DELETE SET NULL`**, like every other optional FK in this schema
(ADR-0028): hard-deleting a symbol must not take the category with it.
The category simply stops supplying a hosted default.

**The trigger** follows the 0078 / 0090 workspace-trigger contract:
validate on INSERT, and on UPDATE only when `default_symbol_id` or
`workspace_id` changes, raising SQLSTATE ``WS001``. The application
validates first (`categories/cad.py::assert_default_symbol`), so reaching
the trigger means something bypassed the service layer. It is a separate
trigger from 0078's parent check so either can be dropped without the
other.

Locks: adding a nullable column with no default is a catalog-only change;
`part_categories` is a few dozen rows per workspace.
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "0092"
down_revision = "0091"
branch_labels = None
depends_on = None


_TRIGGER_FN = """
CREATE OR REPLACE FUNCTION check_part_categories_default_symbol_workspace()
RETURNS trigger AS $$
BEGIN
  IF NEW.default_symbol_id IS NOT NULL AND (
       TG_OP = 'INSERT'
       OR NEW.default_symbol_id IS DISTINCT FROM OLD.default_symbol_id
       OR NEW.workspace_id IS DISTINCT FROM OLD.workspace_id) THEN
    PERFORM 1 FROM eda_symbols
     WHERE id = NEW.default_symbol_id
       AND workspace_id = NEW.workspace_id;
    IF NOT FOUND THEN
      RAISE EXCEPTION 'part_categories.default_symbol_id (%) not in workspace (%)',
        NEW.default_symbol_id, NEW.workspace_id
        USING ERRCODE = 'WS001';
    END IF;
  END IF;
  RETURN NEW;
END;
$$ LANGUAGE plpgsql;
"""


def upgrade() -> None:
    op.add_column(
        "part_categories",
        sa.Column("default_symbol_id", sa.UUID(as_uuid=True), nullable=True),
    )
    op.create_foreign_key(
        "fk_part_categories_default_symbol_id",
        "part_categories",
        "eda_symbols",
        ["default_symbol_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_index(
        "ix_part_categories_default_symbol_id",
        "part_categories",
        ["default_symbol_id"],
        postgresql_where=sa.text("default_symbol_id IS NOT NULL"),
    )
    op.execute(_TRIGGER_FN)
    op.execute("""
    CREATE TRIGGER part_categories_default_symbol_workspace_check
      BEFORE INSERT OR UPDATE OF workspace_id, default_symbol_id
      ON part_categories
      FOR EACH ROW
      EXECUTE FUNCTION check_part_categories_default_symbol_workspace();
    """)


def downgrade() -> None:
    op.execute(
        "DROP TRIGGER IF EXISTS part_categories_default_symbol_workspace_check "
        "ON part_categories;"
    )
    op.execute(
        "DROP FUNCTION IF EXISTS check_part_categories_default_symbol_workspace();"
    )
    op.drop_index(
        "ix_part_categories_default_symbol_id", table_name="part_categories"
    )
    op.drop_constraint(
        "fk_part_categories_default_symbol_id", "part_categories", type_="foreignkey"
    )
    op.drop_column("part_categories", "default_symbol_id")
