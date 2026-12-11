"""Multi-across label rolls + the loaded-media guard.

Revision ID: 0098
Revises: 0097

Three tables gain columns; no new table, so no workspace FK trigger.

* ``label_templates.columns`` / ``column_pitch_mm`` / ``edge_margin_mm`` —
  the owner's PCB-label roll carries six 10x5 mm labels per row. ``columns``
  defaults to 1 so every existing template renders byte-for-byte as before;
  ``edge_margin_mm`` defaults to 0 for the same reason. ``column_pitch_mm``
  is nullable: NULL means "label width" (labels butt together).
  CHECK ``columns BETWEEN 1 AND 12``.
* ``print_jobs.media`` — the media key (``"10x5x6"``) of the roll a job was
  rendered for. NULL on every existing row = unknown, never held.
* ``workspaces.loaded_label_media`` — the roll currently loaded, same key
  shape. NULL = not set: the print service behaves exactly as before.

Locks: ADD COLUMN with a constant default is metadata-only on PG >= 11; the
CHECK is validated against ``label_templates`` (a handful of rows).
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "0098"
down_revision = "0097"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "label_templates",
        sa.Column("columns", sa.Integer(), nullable=False, server_default=sa.text("1")),
    )
    op.add_column(
        "label_templates",
        sa.Column("column_pitch_mm", sa.Numeric(6, 2), nullable=True),
    )
    op.add_column(
        "label_templates",
        sa.Column(
            "edge_margin_mm",
            sa.Numeric(6, 2),
            nullable=False,
            server_default=sa.text("0"),
        ),
    )
    op.create_check_constraint(
        "ck_label_templates_columns", "label_templates", "columns BETWEEN 1 AND 12"
    )
    op.add_column("print_jobs", sa.Column("media", sa.String(40), nullable=True))
    op.add_column(
        "workspaces", sa.Column("loaded_label_media", sa.String(40), nullable=True)
    )


def downgrade() -> None:
    op.drop_column("workspaces", "loaded_label_media")
    op.drop_column("print_jobs", "media")
    op.drop_constraint("ck_label_templates_columns", "label_templates", type_="check")
    op.drop_column("label_templates", "edge_margin_mm")
    op.drop_column("label_templates", "column_pitch_mm")
    op.drop_column("label_templates", "columns")
