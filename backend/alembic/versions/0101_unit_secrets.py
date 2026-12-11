"""Unit secrets: age ciphertext the server cannot read (ADR-0038).

Three workspace-owned tables:

* ``secret_recipients`` — the workspace's age recipients (one per
  YubiKey): a name and the public ``age1…`` recipient string. Archived,
  never deleted. Unique recipient string per workspace among active rows.
* ``unit_secrets`` — one ASCII-armoured age file per (unit, kind, label)
  version. The server stores the ciphertext and never decrypts it; it has
  no key material. A new secret for the same (unit, kind, label)
  supersedes the previous one: the old row stays, ``superseded_at`` and
  ``superseded_by_id`` are set. A partial unique index keeps exactly one
  current row per (workspace, unit, kind, label). The content columns are
  immutable (trigger): only the supersede pair may change, once.
* ``unit_secret_recipients`` — which recipients a ciphertext was
  encrypted to (the client says so; the service checks the claim against
  the age header's recipient stanzas, ``secrets.py::check_age_header``).

Workspace FK triggers follow the ADR-0028 / migration 0090 contract
(SQLSTATE ``WS001``). Hard delete: a unit's secrets go with the unit
(CASCADE, like its events); workspaces CASCADE. A recipient referenced by
a secret cannot be hard-deleted (NO ACTION) — it is archived instead.

Locks: new, empty tables — nothing to scan.
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "0101"
down_revision = "0100"
branch_labels = None
depends_on = None

_ARMOR_HEADER = "-----BEGIN AGE ENCRYPTED FILE-----"
MAX_CIPHERTEXT_BYTES = 65536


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


def _trigger_fn(table: str, refs: tuple[tuple[str, str], ...]) -> str:
    return (
        f"CREATE OR REPLACE FUNCTION check_{table}_workspace_fks()\n"
        "RETURNS trigger AS $$\nBEGIN"
        + "".join(_ref_check(table, c, t) for c, t in refs)
        + "\n  RETURN NEW;\nEND;\n$$ LANGUAGE plpgsql;\n"
    )


_SECRET_REFS = (("unit_id", "units"), ("superseded_by_id", "unit_secrets"))
_LINK_REFS = (("secret_id", "unit_secrets"), ("recipient_id", "secret_recipients"))

# The ciphertext of a stored version never changes; neither does what it
# belongs to. Superseding sets superseded_at / superseded_by_id once.
# created_by may only go from a value to NULL: that is the users FK's
# ON DELETE SET NULL (pg_trigger_depth() > 1: issued by the RI action, not
# by a direct UPDATE), and refusing it would make the author undeletable.
_SECRETS_IMMUTABLE_FN = """
CREATE OR REPLACE FUNCTION unit_secrets_immutable()
RETURNS trigger AS $$
BEGIN
  IF NEW.ciphertext IS DISTINCT FROM OLD.ciphertext
     OR NEW.unit_id IS DISTINCT FROM OLD.unit_id
     OR NEW.workspace_id IS DISTINCT FROM OLD.workspace_id
     OR NEW.kind IS DISTINCT FROM OLD.kind
     OR NEW.label IS DISTINCT FROM OLD.label
     OR NEW.created_at IS DISTINCT FROM OLD.created_at
     OR (NEW.created_by IS DISTINCT FROM OLD.created_by
         AND (NEW.created_by IS NOT NULL OR pg_trigger_depth() < 2))
     OR (OLD.superseded_at IS NOT NULL
         AND NEW.superseded_at IS DISTINCT FROM OLD.superseded_at) THEN
    RAISE EXCEPTION 'unit_secrets row % is immutable', OLD.id
      USING ERRCODE = '23514';
  END IF;
  RETURN NEW;
END;
$$ LANGUAGE plpgsql;
"""


def _create_recipients() -> None:
    op.create_table(
        "secret_recipients",
        sa.Column("id", sa.UUID(as_uuid=True), nullable=False),
        sa.Column("workspace_id", sa.UUID(as_uuid=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_by", sa.UUID(as_uuid=True), nullable=True),
        sa.Column("updated_by", sa.UUID(as_uuid=True), nullable=True),
        sa.Column("archived_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column("age_recipient", sa.String(length=500), nullable=False),
        sa.CheckConstraint(
            "age_recipient LIKE 'age1%'", name="ck_secret_recipients_age_prefix"
        ),
        sa.ForeignKeyConstraint(["workspace_id"], ["workspaces.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["created_by"], ["users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["updated_by"], ["users.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_secret_recipients_workspace_id", "secret_recipients", ["workspace_id"])
    op.create_index("ix_secret_recipients_archived_at", "secret_recipients", ["archived_at"])
    op.create_index(
        "uq_secret_recipients_ws_recipient_active",
        "secret_recipients",
        ["workspace_id", "age_recipient"],
        unique=True,
        postgresql_where=sa.text("archived_at IS NULL"),
    )


def _create_secrets() -> None:
    op.create_table(
        "unit_secrets",
        sa.Column("id", sa.UUID(as_uuid=True), nullable=False),
        sa.Column("workspace_id", sa.UUID(as_uuid=True), nullable=False),
        sa.Column("unit_id", sa.UUID(as_uuid=True), nullable=False),
        sa.Column("kind", sa.String(length=20), nullable=False),
        sa.Column("label", sa.String(length=100), nullable=False, server_default=""),
        sa.Column("ciphertext", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_by", sa.UUID(as_uuid=True), nullable=True),
        sa.Column("superseded_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("superseded_by_id", sa.UUID(as_uuid=True), nullable=True),
        sa.CheckConstraint(
            "kind IN ('mcu_key', 'readout_key', 'bootloader_key', 'sim_pin', "
            "'sim_puk', 'other')",
            name="ck_unit_secrets_kind",
        ),
        sa.CheckConstraint(
            f"left(ciphertext, {len(_ARMOR_HEADER)}) = '{_ARMOR_HEADER}'",
            name="ck_unit_secrets_age_armor",
        ),
        sa.CheckConstraint(
            f"octet_length(ciphertext) <= {MAX_CIPHERTEXT_BYTES}",
            name="ck_unit_secrets_size",
        ),
        sa.CheckConstraint(
            "superseded_by_id IS DISTINCT FROM id", name="ck_unit_secrets_not_self"
        ),
        sa.ForeignKeyConstraint(["workspace_id"], ["workspaces.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["unit_id"], ["units.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["created_by"], ["users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(
            ["superseded_by_id"], ["unit_secrets.id"], ondelete="SET NULL"
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_unit_secrets_ws_unit", "unit_secrets", ["workspace_id", "unit_id"])
    op.create_index(
        "uq_unit_secrets_current",
        "unit_secrets",
        ["workspace_id", "unit_id", "kind", "label"],
        unique=True,
        postgresql_where=sa.text("superseded_at IS NULL"),
    )
    op.execute(_trigger_fn("unit_secrets", _SECRET_REFS))
    op.execute("""
    CREATE TRIGGER unit_secrets_workspace_fk_check
      BEFORE INSERT OR UPDATE OF workspace_id, unit_id, superseded_by_id ON unit_secrets
      FOR EACH ROW EXECUTE FUNCTION check_unit_secrets_workspace_fks();
    """)
    op.execute(_SECRETS_IMMUTABLE_FN)
    op.execute("""
    CREATE TRIGGER unit_secrets_immutable_check
      BEFORE UPDATE ON unit_secrets
      FOR EACH ROW EXECUTE FUNCTION unit_secrets_immutable();
    """)


def _create_links() -> None:
    op.create_table(
        "unit_secret_recipients",
        sa.Column("workspace_id", sa.UUID(as_uuid=True), nullable=False),
        sa.Column("secret_id", sa.UUID(as_uuid=True), nullable=False),
        sa.Column("recipient_id", sa.UUID(as_uuid=True), nullable=False),
        sa.ForeignKeyConstraint(["workspace_id"], ["workspaces.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["secret_id"], ["unit_secrets.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["recipient_id"], ["secret_recipients.id"]),
        sa.PrimaryKeyConstraint("secret_id", "recipient_id"),
    )
    op.create_index(
        "ix_unit_secret_recipients_ws_recipient",
        "unit_secret_recipients",
        ["workspace_id", "recipient_id"],
    )
    op.execute(_trigger_fn("unit_secret_recipients", _LINK_REFS))
    op.execute("""
    CREATE TRIGGER unit_secret_recipients_workspace_fk_check
      BEFORE INSERT OR UPDATE OF workspace_id, secret_id, recipient_id
      ON unit_secret_recipients
      FOR EACH ROW EXECUTE FUNCTION check_unit_secret_recipients_workspace_fks();
    """)


def upgrade() -> None:
    _create_recipients()
    _create_secrets()
    _create_links()


def downgrade() -> None:
    op.execute(
        "DROP TRIGGER IF EXISTS unit_secret_recipients_workspace_fk_check "
        "ON unit_secret_recipients;"
    )
    op.execute("DROP TRIGGER IF EXISTS unit_secrets_immutable_check ON unit_secrets;")
    op.execute("DROP TRIGGER IF EXISTS unit_secrets_workspace_fk_check ON unit_secrets;")
    op.drop_table("unit_secret_recipients")
    op.drop_table("unit_secrets")
    op.drop_table("secret_recipients")
    op.execute("DROP FUNCTION IF EXISTS check_unit_secret_recipients_workspace_fks();")
    op.execute("DROP FUNCTION IF EXISTS unit_secrets_immutable();")
    op.execute("DROP FUNCTION IF EXISTS check_unit_secrets_workspace_fks();")
