"""Several SPICE models per part, with origin and conditions: `part_spice_models` (SM-020 part 2).

A part had one SPICE model, `part_eda.spice_datafile_id`, and nothing said
where it came from or which operating point it describes. A capacitor's
Murata models come one file per DC bias and temperature, so a part needs
several. One row per (part, file):

* ``origin`` — ``vendor`` / ``murata_mirror`` / ``converted`` / ``user``,
  pinned by a CHECK; NULL when unknown.
* ``dc_v`` / ``temp_c`` — the operating point, NULL when the model is not
  specific to one.
* ``note`` — free text.

``part_eda.spice_datafile_id`` stays the DEFAULT model (the one the KiCad
sim binding uses). A row may describe it too; that is how the existing
models get an origin.

The workspace FK trigger follows the 0064 / 0079 / 0090 contract — validate
``part_id`` and ``datafile_id`` against ``workspace_id`` on INSERT and when
any of them changes, SQLSTATE ``WS001``.

Hard delete: CASCADE from ``parts``, ``eda_datafiles`` and ``workspaces``.

Locks: a new, empty table — nothing to scan.
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "0091"
down_revision = "0090"
branch_labels = None
depends_on = None


_TRIGGER_FN = """
CREATE OR REPLACE FUNCTION check_part_spice_models_workspace_fks()
RETURNS trigger AS $$
BEGIN
  IF TG_OP = 'INSERT' OR NEW.part_id IS DISTINCT FROM OLD.part_id
     OR NEW.workspace_id IS DISTINCT FROM OLD.workspace_id THEN
    PERFORM 1 FROM parts
     WHERE id = NEW.part_id
       AND workspace_id = NEW.workspace_id;
    IF NOT FOUND THEN
      RAISE EXCEPTION 'part_spice_models.part_id (%) not in workspace (%)',
        NEW.part_id, NEW.workspace_id
        USING ERRCODE = 'WS001';
    END IF;
  END IF;
  IF TG_OP = 'INSERT' OR NEW.datafile_id IS DISTINCT FROM OLD.datafile_id
     OR NEW.workspace_id IS DISTINCT FROM OLD.workspace_id THEN
    PERFORM 1 FROM eda_datafiles
     WHERE id = NEW.datafile_id
       AND workspace_id = NEW.workspace_id;
    IF NOT FOUND THEN
      RAISE EXCEPTION 'part_spice_models.datafile_id (%) not in workspace (%)',
        NEW.datafile_id, NEW.workspace_id
        USING ERRCODE = 'WS001';
    END IF;
  END IF;
  RETURN NEW;
END;
$$ LANGUAGE plpgsql;
"""


def upgrade() -> None:
    op.create_table(
        "part_spice_models",
        sa.Column("id", sa.UUID(as_uuid=True), nullable=False),
        sa.Column("workspace_id", sa.UUID(as_uuid=True), nullable=False),
        sa.Column("part_id", sa.UUID(as_uuid=True), nullable=False),
        sa.Column("datafile_id", sa.UUID(as_uuid=True), nullable=False),
        sa.Column("origin", sa.String(length=20), nullable=True),
        sa.Column("dc_v", sa.Numeric(10, 3), nullable=True),
        sa.Column("temp_c", sa.Numeric(7, 2), nullable=True),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("created_by", sa.UUID(as_uuid=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "origin IS NULL OR origin IN ('vendor', 'murata_mirror', 'converted', 'user')",
            name="ck_part_spice_models_origin",
        ),
        sa.ForeignKeyConstraint(["workspace_id"], ["workspaces.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["part_id"], ["parts.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["datafile_id"], ["eda_datafiles.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["created_by"], ["users.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "uq_part_spice_models_part_file",
        "part_spice_models",
        ["workspace_id", "part_id", "datafile_id"],
        unique=True,
    )
    op.execute(_TRIGGER_FN)
    op.execute("""
    CREATE TRIGGER part_spice_models_workspace_fk_check
      BEFORE INSERT OR UPDATE OF workspace_id, part_id, datafile_id
      ON part_spice_models
      FOR EACH ROW
      EXECUTE FUNCTION check_part_spice_models_workspace_fks();
    """)


def downgrade() -> None:
    op.execute(
        "DROP TRIGGER IF EXISTS part_spice_models_workspace_fk_check ON part_spice_models;"
    )
    op.execute("DROP FUNCTION IF EXISTS check_part_spice_models_workspace_fks();")
    op.drop_index("uq_part_spice_models_part_file", table_name="part_spice_models")
    op.drop_table("part_spice_models")
