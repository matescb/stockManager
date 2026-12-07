"""Per-category package -> footprint map: `category_package_footprints`.

Revision ID: 0093
Revises: 0092

Parametric CAD, phase 1. A part in a parametric class (resistor,
capacitor, LED, …) gets its footprint from its `package` spec instead of
from a footprint attached to the part: `kicad_library.py` normalises the
part's `package` to a code (`"0402 (1005 Metric)"` -> `0402`,
`domain/eda/package_code.py`) and looks it up here, on the part's
category and then its ancestors, nearest first (ADR-0037).

**Per category, never global.** The owner's rule: each class keeps its
own canonical footprint with its own 3D model — a capacitor body, a
resistor body, an LED body — even where the pads are identical. So
`Capacitors` maps `0402` to `C_0402_1005Metric` and `Resistors` maps
`0402` to `R_0402_1005Metric`; there is no workspace-wide package table
for one class to leak into another through.

Columns:

* ``package`` — the NORMALISED code (`package_code.normalize`), so a
  lookup with a normalised part spec is an equality match. String(40):
  the longest KiCad package code in the canonical list is well under it.
* ``footprint_id`` — a footprint this workspace hosts.
* ``created_by`` / ``created_at`` / ``updated_at`` — who set the row.
  Every write also goes to `audit_log`.

Unique ``(workspace_id, category_id, package)``: one footprint per code
per category. Re-pointing a code is an UPDATE of the row.

Hard delete: CASCADE from ``workspaces``, ``part_categories`` and
``eda_footprints`` — a mapping means nothing without either end, and an
archived (not deleted) footprint is skipped by the resolver instead.
``created_by`` is SET NULL.

The workspace FK trigger follows the 0064 / 0079 / 0090 contract —
validate ``category_id`` AND ``footprint_id`` against ``workspace_id`` on
INSERT and when any of the three changes, SQLSTATE ``WS001``.

Locks: a new, empty table — nothing to scan.
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "0093"
down_revision = "0092"
branch_labels = None
depends_on = None


_TRIGGER_FN = """
CREATE OR REPLACE FUNCTION check_category_package_footprints_workspace_fks()
RETURNS trigger AS $$
BEGIN
  IF TG_OP = 'INSERT' OR NEW.category_id IS DISTINCT FROM OLD.category_id
     OR NEW.workspace_id IS DISTINCT FROM OLD.workspace_id THEN
    PERFORM 1 FROM part_categories
     WHERE id = NEW.category_id
       AND workspace_id = NEW.workspace_id;
    IF NOT FOUND THEN
      RAISE EXCEPTION 'category_package_footprints.category_id (%) not in workspace (%)',
        NEW.category_id, NEW.workspace_id
        USING ERRCODE = 'WS001';
    END IF;
  END IF;
  IF TG_OP = 'INSERT' OR NEW.footprint_id IS DISTINCT FROM OLD.footprint_id
     OR NEW.workspace_id IS DISTINCT FROM OLD.workspace_id THEN
    PERFORM 1 FROM eda_footprints
     WHERE id = NEW.footprint_id
       AND workspace_id = NEW.workspace_id;
    IF NOT FOUND THEN
      RAISE EXCEPTION 'category_package_footprints.footprint_id (%) not in workspace (%)',
        NEW.footprint_id, NEW.workspace_id
        USING ERRCODE = 'WS001';
    END IF;
  END IF;
  RETURN NEW;
END;
$$ LANGUAGE plpgsql;
"""


def upgrade() -> None:
    op.create_table(
        "category_package_footprints",
        sa.Column("id", sa.UUID(as_uuid=True), nullable=False),
        sa.Column("workspace_id", sa.UUID(as_uuid=True), nullable=False),
        sa.Column("category_id", sa.UUID(as_uuid=True), nullable=False),
        sa.Column("package", sa.String(length=40), nullable=False),
        sa.Column("footprint_id", sa.UUID(as_uuid=True), nullable=False),
        sa.Column("created_by", sa.UUID(as_uuid=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["workspace_id"], ["workspaces.id"], ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["category_id"], ["part_categories.id"], ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["footprint_id"], ["eda_footprints.id"], ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(["created_by"], ["users.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "uq_category_package_footprints_ws_cat_pkg",
        "category_package_footprints",
        ["workspace_id", "category_id", "package"],
        unique=True,
    )
    op.create_index(
        "ix_category_package_footprints_footprint_id",
        "category_package_footprints",
        ["footprint_id"],
    )
    op.execute(_TRIGGER_FN)
    op.execute("""
    CREATE TRIGGER category_package_footprints_workspace_fk_check
      BEFORE INSERT OR UPDATE OF workspace_id, category_id, footprint_id
      ON category_package_footprints
      FOR EACH ROW
      EXECUTE FUNCTION check_category_package_footprints_workspace_fks();
    """)


def downgrade() -> None:
    op.execute(
        "DROP TRIGGER IF EXISTS category_package_footprints_workspace_fk_check "
        "ON category_package_footprints;"
    )
    op.execute(
        "DROP FUNCTION IF EXISTS check_category_package_footprints_workspace_fks();"
    )
    op.drop_index(
        "ix_category_package_footprints_footprint_id",
        table_name="category_package_footprints",
    )
    op.drop_index(
        "uq_category_package_footprints_ws_cat_pkg",
        table_name="category_package_footprints",
    )
    op.drop_table("category_package_footprints")
