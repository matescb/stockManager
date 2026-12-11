"""Make a unit codeable: ``'unit'`` joins the object-code entity types.

A unit's serial IS its object code (ADR-0038) — the code on the
pre-printed 10x5 mm label. ``object_codes.entity_type`` and
``label_templates.entity_type`` share one closed set
(``CODE_ENTITY_TYPES`` / ``LABEL_ENTITY_TYPES``), so both CHECKs are
swapped together.

The swap is drop-then-add. Adding a CHECK validates existing rows under an
ACCESS EXCLUSIVE lock; both tables are small and every existing row
satisfies the widened set, so this is a brief lock and cannot fail.
"""

from __future__ import annotations

from alembic import op

revision = "0100"
down_revision = "0099"
branch_labels = None
depends_on = None

_OLD = "entity_type IN ('build', 'lot', 'order', 'part', 'storage_location')"
_NEW = "entity_type IN ('build', 'lot', 'order', 'part', 'storage_location', 'unit')"

_CHECKS = (
    ("object_codes", "ck_object_codes_entity_type"),
    ("label_templates", "ck_label_templates_entity_type"),
)


def upgrade() -> None:
    for table, name in _CHECKS:
        op.drop_constraint(name, table, type_="check")
        op.create_check_constraint(name, table, _NEW)


def downgrade() -> None:
    for table, _name in _CHECKS:
        op.execute(f"DELETE FROM {table} WHERE entity_type = 'unit'")
    for table, name in _CHECKS:
        op.drop_constraint(name, table, type_="check")
        op.create_check_constraint(name, table, _OLD)
