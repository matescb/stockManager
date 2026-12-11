"""Units — individually tracked physical items (ADR-0038).

Four workspace-owned tables:

* ``places`` — whereabouts outside the owner's storage: customers, sites
  (optionally under a customer), repair shops. Unique name per workspace
  among active rows.
* ``units`` — one physical item (a board, a device, a modem, a SIM).
  ``state`` / ``fw_*`` / ``storage_location_id`` / ``place_id`` /
  ``parent_unit_id`` are a CACHE of ``unit_events``, written only by
  ``domain/units/service.py::record_event``. At most one of
  ``storage_location_id`` and ``place_id`` is set (CHECK); a unit with a
  parent is where its parent is, so a contained unit carries neither.
* ``unit_identifiers`` — extra identifiers (MCU UID, IMEI, ICCID, MAC …),
  unique per (workspace, kind, value).
* ``unit_events`` — the append-only history. ``seq`` (identity) is the
  replay order. UPDATE is always refused; DELETE is refused unless the
  owning unit or workspace row is already gone (the ON DELETE CASCADE
  path), so history only disappears together with what it describes.

Workspace FK triggers follow the ADR-0028 / migration 0090 contract: on
INSERT, and on UPDATE when a referenced column changes, every non-NULL
cross-table reference must resolve in the row's workspace, else SQLSTATE
``WS001``.

Hard delete (ADR-0028): parts, lots, order entries, builds, storage
locations, places and parent units are SET NULL on the unit — a unit's
history outlives them. Workspaces CASCADE.

Locks: new, empty tables — nothing to scan.
"""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "0099"
down_revision = "0098"
branch_labels = None
depends_on = None


_PLACES_TRIGGER_FN = """
CREATE OR REPLACE FUNCTION check_places_workspace_fks()
RETURNS trigger AS $$
BEGIN
  IF NEW.parent_place_id IS NOT NULL AND (
       TG_OP = 'INSERT'
       OR NEW.parent_place_id IS DISTINCT FROM OLD.parent_place_id
       OR NEW.workspace_id IS DISTINCT FROM OLD.workspace_id) THEN
    PERFORM 1 FROM places
     WHERE id = NEW.parent_place_id AND workspace_id = NEW.workspace_id;
    IF NOT FOUND THEN
      RAISE EXCEPTION 'places.parent_place_id (%) not in workspace (%)',
        NEW.parent_place_id, NEW.workspace_id USING ERRCODE = 'WS001';
    END IF;
  END IF;
  RETURN NEW;
END;
$$ LANGUAGE plpgsql;
"""

# (column, referenced table) pairs validated by the units trigger.
_UNIT_REFS = (
    ("part_id", "parts"),
    ("source_lot_id", "lots"),
    ("source_order_entry_id", "order_entries"),
    ("source_build_id", "builds"),
    ("storage_location_id", "storage_locations"),
    ("place_id", "places"),
    ("parent_unit_id", "units"),
)


def _ref_check(table: str, column: str, ref_table: str) -> str:
    return f"""
  IF NEW.{column} IS NOT NULL AND (
       TG_OP = 'INSERT'
       OR NEW.{column} IS DISTINCT FROM OLD.{column}
       OR NEW.workspace_id IS DISTINCT FROM OLD.workspace_id) THEN
    PERFORM 1 FROM {ref_table}
     WHERE id = NEW.{column} AND workspace_id = NEW.workspace_id;
    IF NOT FOUND THEN
      RAISE EXCEPTION '{table}.{column} (%) not in workspace (%)',
        NEW.{column}, NEW.workspace_id USING ERRCODE = 'WS001';
    END IF;
  END IF;"""


_UNITS_TRIGGER_FN = (
    "CREATE OR REPLACE FUNCTION check_units_workspace_fks()\n"
    "RETURNS trigger AS $$\nBEGIN"
    + "".join(_ref_check("units", c, t) for c, t in _UNIT_REFS)
    + "\n  RETURN NEW;\nEND;\n$$ LANGUAGE plpgsql;\n"
)

_CHILD_TRIGGER_FN = """
CREATE OR REPLACE FUNCTION check_{table}_workspace_fks()
RETURNS trigger AS $$
BEGIN
  IF TG_OP = 'INSERT' OR NEW.unit_id IS DISTINCT FROM OLD.unit_id
     OR NEW.workspace_id IS DISTINCT FROM OLD.workspace_id THEN
    PERFORM 1 FROM units
     WHERE id = NEW.unit_id AND workspace_id = NEW.workspace_id;
    IF NOT FOUND THEN
      RAISE EXCEPTION '{table}.unit_id (%) not in workspace (%)',
        NEW.unit_id, NEW.workspace_id USING ERRCODE = 'WS001';
    END IF;
  END IF;
  RETURN NEW;
END;
$$ LANGUAGE plpgsql;
"""

# Append-only, the way the stock ledger is. The one legal UPDATE is the
# ON DELETE SET NULL of a referenced actor user, api token or stock
# entry: those columns may go from a value to NULL, and nothing else in
# the row may change (compared as jsonb with the three columns removed,
# so a column added later is covered without touching this function).
# pg_trigger_depth() > 1 limits it to the RI action itself: a direct
# UPDATE that blanks the actor is still refused. A
# DELETE is legal only as the cascade of deleting the unit or the
# workspace (by the time the RI cascade runs, the parent row is gone).
_EVENTS_APPEND_ONLY_FN = """
CREATE OR REPLACE FUNCTION unit_events_append_only()
RETURNS trigger AS $$
BEGIN
  IF TG_OP = 'UPDATE' THEN
    IF pg_trigger_depth() > 1
       AND (to_jsonb(NEW) - 'actor_user_id' - 'actor_token_id' - 'stock_entry_id')
         = (to_jsonb(OLD) - 'actor_user_id' - 'actor_token_id' - 'stock_entry_id')
       AND (NEW.actor_user_id IS NOT DISTINCT FROM OLD.actor_user_id
            OR NEW.actor_user_id IS NULL)
       AND (NEW.actor_token_id IS NOT DISTINCT FROM OLD.actor_token_id
            OR NEW.actor_token_id IS NULL)
       AND (NEW.stock_entry_id IS NOT DISTINCT FROM OLD.stock_entry_id
            OR NEW.stock_entry_id IS NULL) THEN
      RETURN NEW;
    END IF;
    RAISE EXCEPTION 'unit_events is append-only (UPDATE of %)', OLD.id
      USING ERRCODE = '23514';
  END IF;
  IF EXISTS (SELECT 1 FROM units WHERE id = OLD.unit_id)
     AND EXISTS (SELECT 1 FROM workspaces WHERE id = OLD.workspace_id) THEN
    RAISE EXCEPTION 'unit_events is append-only (DELETE of %)', OLD.id
      USING ERRCODE = '23514';
  END IF;
  RETURN OLD;
END;
$$ LANGUAGE plpgsql;
"""


def _workspace_owned_columns() -> list[sa.Column]:
    return [
        sa.Column("id", sa.UUID(as_uuid=True), nullable=False),
        sa.Column("workspace_id", sa.UUID(as_uuid=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_by", sa.UUID(as_uuid=True), nullable=True),
        sa.Column("updated_by", sa.UUID(as_uuid=True), nullable=True),
        sa.Column("archived_at", sa.DateTime(timezone=True), nullable=True),
    ]


def _workspace_owned_fks() -> list[sa.ForeignKeyConstraint]:
    return [
        sa.ForeignKeyConstraint(["workspace_id"], ["workspaces.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["created_by"], ["users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["updated_by"], ["users.id"], ondelete="SET NULL"),
    ]


def _create_places() -> None:
    op.create_table(
        "places",
        *_workspace_owned_columns(),
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column("kind", sa.String(length=20), nullable=False),
        sa.Column("parent_place_id", sa.UUID(as_uuid=True), nullable=True),
        sa.Column("note", sa.Text(), nullable=True),
        sa.CheckConstraint(
            "kind IN ('customer', 'site', 'repair', 'other')", name="ck_places_kind"
        ),
        sa.CheckConstraint("parent_place_id IS DISTINCT FROM id", name="ck_places_not_self"),
        *_workspace_owned_fks(),
        sa.ForeignKeyConstraint(["parent_place_id"], ["places.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_places_workspace_id", "places", ["workspace_id"])
    op.create_index("ix_places_archived_at", "places", ["archived_at"])
    op.create_index(
        "uq_places_ws_name_active",
        "places",
        ["workspace_id", "name"],
        unique=True,
        postgresql_where=sa.text("archived_at IS NULL"),
    )
    op.execute(_PLACES_TRIGGER_FN)
    op.execute("""
    CREATE TRIGGER places_workspace_fk_check
      BEFORE INSERT OR UPDATE OF workspace_id, parent_place_id ON places
      FOR EACH ROW EXECUTE FUNCTION check_places_workspace_fks();
    """)


def _create_units() -> None:
    op.create_table(
        "units",
        *_workspace_owned_columns(),
        sa.Column("part_id", sa.UUID(as_uuid=True), nullable=True),
        sa.Column("kind", sa.String(length=20), nullable=False),
        sa.Column("hw_revision", sa.String(length=50), nullable=True),
        sa.Column("state", sa.String(length=20), nullable=False),
        sa.Column("source_lot_id", sa.UUID(as_uuid=True), nullable=True),
        sa.Column("source_order_entry_id", sa.UUID(as_uuid=True), nullable=True),
        sa.Column("source_build_id", sa.UUID(as_uuid=True), nullable=True),
        sa.Column("storage_location_id", sa.UUID(as_uuid=True), nullable=True),
        sa.Column("place_id", sa.UUID(as_uuid=True), nullable=True),
        sa.Column("parent_unit_id", sa.UUID(as_uuid=True), nullable=True),
        sa.Column("fw_version", sa.String(length=100), nullable=True),
        sa.Column("fw_image_sha256", sa.String(length=64), nullable=True),
        sa.Column("note", sa.Text(), nullable=True),
        sa.CheckConstraint(
            "kind IN ('board', 'device', 'module', 'sim', 'other')", name="ck_units_kind"
        ),
        sa.CheckConstraint(
            "state IN ('received', 'assembled', 'flashed', 'tested', 'installed', "
            "'deployed', 'returned', 'repair', 'scrapped')",
            name="ck_units_state",
        ),
        sa.CheckConstraint(
            "NOT (storage_location_id IS NOT NULL AND place_id IS NOT NULL)",
            name="ck_units_one_location",
        ),
        sa.CheckConstraint(
            "parent_unit_id IS NULL OR (storage_location_id IS NULL AND place_id IS NULL)",
            name="ck_units_contained_has_no_location",
        ),
        sa.CheckConstraint("parent_unit_id IS DISTINCT FROM id", name="ck_units_not_self"),
        *_workspace_owned_fks(),
        sa.ForeignKeyConstraint(["part_id"], ["parts.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["source_lot_id"], ["lots.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(
            ["source_order_entry_id"], ["order_entries.id"], ondelete="SET NULL"
        ),
        sa.ForeignKeyConstraint(["source_build_id"], ["builds.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(
            ["storage_location_id"], ["storage_locations.id"], ondelete="SET NULL"
        ),
        sa.ForeignKeyConstraint(["place_id"], ["places.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["parent_unit_id"], ["units.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_units_workspace_id", "units", ["workspace_id"])
    op.create_index("ix_units_archived_at", "units", ["archived_at"])
    op.create_index("ix_units_ws_part", "units", ["workspace_id", "part_id"])
    op.create_index("ix_units_ws_state", "units", ["workspace_id", "state"])
    op.create_index("ix_units_ws_parent", "units", ["workspace_id", "parent_unit_id"])
    op.create_index("ix_units_ws_place", "units", ["workspace_id", "place_id"])
    op.create_index("ix_units_ws_storage", "units", ["workspace_id", "storage_location_id"])
    op.create_index("ix_units_ws_source_lot", "units", ["workspace_id", "source_lot_id"])
    op.execute(_UNITS_TRIGGER_FN)
    cols = ", ".join(["workspace_id", *(c for c, _ in _UNIT_REFS)])
    op.execute(f"""
    CREATE TRIGGER units_workspace_fk_check
      BEFORE INSERT OR UPDATE OF {cols} ON units
      FOR EACH ROW EXECUTE FUNCTION check_units_workspace_fks();
    """)


def _create_identifiers() -> None:
    op.create_table(
        "unit_identifiers",
        sa.Column("id", sa.UUID(as_uuid=True), nullable=False),
        sa.Column("workspace_id", sa.UUID(as_uuid=True), nullable=False),
        sa.Column("unit_id", sa.UUID(as_uuid=True), nullable=False),
        sa.Column("kind", sa.String(length=20), nullable=False),
        sa.Column("value", sa.String(length=200), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_by", sa.UUID(as_uuid=True), nullable=True),
        sa.CheckConstraint(
            "kind IN ('mcu_uid', 'imei', 'iccid', 'imsi', 'msisdn', 'mac', 'eui64', "
            "'vendor_serial', 'other')",
            name="ck_unit_identifiers_kind",
        ),
        sa.ForeignKeyConstraint(["workspace_id"], ["workspaces.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["unit_id"], ["units.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["created_by"], ["users.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "uq_unit_identifiers_ws_kind_value",
        "unit_identifiers",
        ["workspace_id", "kind", "value"],
        unique=True,
    )
    op.create_index("ix_unit_identifiers_ws_unit", "unit_identifiers", ["workspace_id", "unit_id"])
    op.execute(_CHILD_TRIGGER_FN.format(table="unit_identifiers"))
    op.execute("""
    CREATE TRIGGER unit_identifiers_workspace_fk_check
      BEFORE INSERT OR UPDATE OF workspace_id, unit_id ON unit_identifiers
      FOR EACH ROW EXECUTE FUNCTION check_unit_identifiers_workspace_fks();
    """)


def _create_events() -> None:
    op.create_table(
        "unit_events",
        sa.Column("id", sa.UUID(as_uuid=True), nullable=False),
        sa.Column("seq", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("workspace_id", sa.UUID(as_uuid=True), nullable=False),
        sa.Column("unit_id", sa.UUID(as_uuid=True), nullable=False),
        sa.Column("kind", sa.String(length=30), nullable=False),
        sa.Column(
            "payload",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("recorded_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("actor_user_id", sa.UUID(as_uuid=True), nullable=True),
        sa.Column("actor_token_id", sa.UUID(as_uuid=True), nullable=True),
        sa.Column("station", sa.String(length=100), nullable=True),
        sa.Column("idempotency_key", sa.String(length=200), nullable=True),
        sa.Column("stock_entry_id", sa.UUID(as_uuid=True), nullable=True),
        sa.CheckConstraint(
            "kind IN ('created', 'state_changed', 'fw_flashed', 'test_result', "
            "'modification', 'moved', 'installed', 'removed', 'identifier_added', "
            "'secret_added', 'note')",
            name="ck_unit_events_kind",
        ),
        sa.ForeignKeyConstraint(["workspace_id"], ["workspaces.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["unit_id"], ["units.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["actor_user_id"], ["users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["actor_token_id"], ["api_tokens.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(
            ["stock_entry_id"], ["stock_entries.id"], ondelete="SET NULL"
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("seq", name="uq_unit_events_seq"),
    )
    op.create_index("ix_unit_events_ws_unit_seq", "unit_events", ["workspace_id", "unit_id", "seq"])
    op.create_index(
        "uq_unit_events_ws_idem",
        "unit_events",
        ["workspace_id", "idempotency_key"],
        unique=True,
        postgresql_where=sa.text("idempotency_key IS NOT NULL"),
    )
    op.execute(_CHILD_TRIGGER_FN.format(table="unit_events"))
    op.execute("""
    CREATE TRIGGER unit_events_workspace_fk_check
      BEFORE INSERT ON unit_events
      FOR EACH ROW EXECUTE FUNCTION check_unit_events_workspace_fks();
    """)
    op.execute(_EVENTS_APPEND_ONLY_FN)
    op.execute("""
    CREATE TRIGGER unit_events_append_only_check
      BEFORE UPDATE OR DELETE ON unit_events
      FOR EACH ROW EXECUTE FUNCTION unit_events_append_only();
    """)


def upgrade() -> None:
    _create_places()
    _create_units()
    _create_identifiers()
    _create_events()


def downgrade() -> None:
    op.execute("DROP TRIGGER IF EXISTS unit_events_append_only_check ON unit_events;")
    op.execute("DROP TRIGGER IF EXISTS unit_events_workspace_fk_check ON unit_events;")
    op.execute("DROP TRIGGER IF EXISTS unit_identifiers_workspace_fk_check ON unit_identifiers;")
    op.execute("DROP TRIGGER IF EXISTS units_workspace_fk_check ON units;")
    op.execute("DROP TRIGGER IF EXISTS places_workspace_fk_check ON places;")
    op.drop_table("unit_events")
    op.drop_table("unit_identifiers")
    op.drop_table("units")
    op.drop_table("places")
    op.execute("DROP FUNCTION IF EXISTS unit_events_append_only();")
    op.execute("DROP FUNCTION IF EXISTS check_unit_events_workspace_fks();")
    op.execute("DROP FUNCTION IF EXISTS check_unit_identifiers_workspace_fks();")
    op.execute("DROP FUNCTION IF EXISTS check_units_workspace_fks();")
    op.execute("DROP FUNCTION IF EXISTS check_places_workspace_fks();")
