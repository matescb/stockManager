"""Unit secrets service — store age ciphertext, never read it (ADR-0038).

The server's whole job is bookkeeping: check that what arrives is shaped
like an ASCII-armoured age file, that the client claims at least
:data:`MIN_RECIPIENTS` distinct active recipients of this workspace, keep
every version (a new secret for the same (unit, kind, label) supersedes
the old one, which stays), and hand the ciphertext back on the one
dedicated route. There is no decrypt path and no key material here.

Nothing in this module logs, raises or returns ciphertext except
:func:`fetch_ciphertext`. Error messages never echo the submitted value.

Adding a secret writes a ``secret_added`` unit event through
``service.record_event`` carrying ``kind`` and ``label`` only. Reading the
ciphertext writes no event (the route writes an audit row instead).
"""

from __future__ import annotations

import re
import uuid
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session, undefer

from app.core.time import utcnow
from app.domain.units import service as units_service
from app.domain.units.models import Unit
from app.domain.units.secret_models import (
    AGE_ARMOR_FOOTER,
    AGE_ARMOR_HEADER,
    MAX_CIPHERTEXT_BYTES,
    MIN_RECIPIENTS,
    SECRET_KINDS,
    SecretRecipient,
    UnitSecret,
    UnitSecretRecipient,
)
from app.domain.workspaces.models import Workspace

SecretError = units_service.UnitError

_BECH32_CHARSET = "qpzry9x8gf2tvdw0s3jn54khce6mua7l"
_BECH32_GEN = (0x3B6A57B2, 0x26508E6D, 0x1EA119FA, 0x3D4233DD, 0x2A1462B3)
_HRP_RE = re.compile(r"^age(1[a-z0-9-]+)?$")
_BASE64_LINE_RE = re.compile(r"^[A-Za-z0-9+/]*={0,2}$")
MAX_RECIPIENT_LENGTH = 500


def _invalid(code: str, message: str) -> SecretError:
    return SecretError(422, code, message)


# --- recipients ------------------------------------------------------------------


def _bech32_polymod(values: list[int]) -> int:
    chk = 1
    for value in values:
        top = chk >> 25
        chk = (chk & 0x1FFFFFF) << 5 ^ value
        for i, gen in enumerate(_BECH32_GEN):
            chk ^= gen if (top >> i) & 1 else 0
    return chk


def _bech32_valid(hrp: str, data: str) -> bool:
    expanded = [ord(c) >> 5 for c in hrp] + [0] + [ord(c) & 31 for c in hrp]
    return _bech32_polymod(expanded + [_BECH32_CHARSET.index(c) for c in data]) == 1


def normalize_recipient(raw: str) -> str:
    """A canonical ``age1…`` recipient (native X25519 or plugin, e.g. YubiKey).

    Bech32 is case-insensitive but never mixed-case; age emits lowercase.
    The checksum is verified so a mistyped key is refused here rather than
    at encryption time on someone's workstation.
    """
    value = (raw or "").strip()
    if value != value.lower() and value != value.upper():
        raise _invalid("secret_recipient.invalid", "recipient must not be mixed-case")
    value = value.lower()
    if len(value) > MAX_RECIPIENT_LENGTH or not value.startswith("age1"):
        raise _invalid("secret_recipient.invalid", "recipient must be an age1… public key")
    hrp, _, data = value.rpartition("1")
    if (
        not _HRP_RE.match(hrp)
        or len(data) < 20
        or any(c not in _BECH32_CHARSET for c in data)
        or not _bech32_valid(hrp, data)
    ):
        raise _invalid("secret_recipient.invalid", "recipient is not a valid age1… public key")
    return value


def list_recipients(
    db: Session, *, workspace_id: UUID, archived: bool | None = False
) -> list[SecretRecipient]:
    stmt = select(SecretRecipient).where(SecretRecipient.workspace_id == workspace_id)
    if archived is not None:
        stmt = stmt.where(
            SecretRecipient.archived_at.is_not(None)
            if archived
            else SecretRecipient.archived_at.is_(None)
        )
    return list(db.execute(stmt.order_by(SecretRecipient.created_at)).scalars())


def get_recipient(db: Session, *, workspace_id: UUID, recipient_id: UUID) -> SecretRecipient:
    row = db.execute(
        select(SecretRecipient).where(
            SecretRecipient.id == recipient_id, SecretRecipient.workspace_id == workspace_id
        )
    ).scalar_one_or_none()
    if row is None:
        raise SecretError(404, "secret_recipient.not_found", "recipient not found")
    return row


def create_recipient(
    db: Session, *, ws: Workspace, user_id: UUID | None, name: str, age_recipient: str
) -> SecretRecipient:
    value = normalize_recipient(age_recipient)
    clean_name = name.strip()
    if not clean_name:
        raise _invalid("secret_recipient.invalid", "name is required")
    taken = db.execute(
        select(SecretRecipient.id).where(
            SecretRecipient.workspace_id == ws.id,
            SecretRecipient.age_recipient == value,
            SecretRecipient.archived_at.is_(None),
        )
    ).first()
    if taken is not None:
        raise SecretError(
            409,
            "secret_recipient.taken",
            "recipient already active in this workspace",
            existing_id=str(taken.id),
        )
    row = SecretRecipient(
        workspace_id=ws.id,
        name=clean_name,
        age_recipient=value,
        created_by=user_id,
        updated_by=user_id,
    )
    db.add(row)
    db.flush()
    return row


def archive_recipient(
    db: Session, *, workspace_id: UUID, recipient_id: UUID, user_id: UUID | None
) -> SecretRecipient:
    row = get_recipient(db, workspace_id=workspace_id, recipient_id=recipient_id)
    if row.archived_at is None:
        row.archived_at = utcnow()
        row.updated_by = user_id
        db.flush()
    return row


# --- ciphertext ----------------------------------------------------------------------


def validate_ciphertext(ciphertext: str) -> None:
    """Shape check only: an ASCII-armoured age file within the size cap.

    The server cannot (and must not try to) check that it decrypts.
    Messages never include the submitted text.
    """
    if not isinstance(ciphertext, str) or not ciphertext:
        raise _invalid("unit_secret.invalid", "ciphertext is required")
    if not ciphertext.isascii():
        raise _invalid("unit_secret.invalid", "ciphertext must be ASCII armour")
    if len(ciphertext.encode("ascii")) > MAX_CIPHERTEXT_BYTES:
        raise SecretError(
            413,
            "unit_secret.too_large",
            f"ciphertext exceeds {MAX_CIPHERTEXT_BYTES} bytes",
            max_bytes=MAX_CIPHERTEXT_BYTES,
        )
    lines = [line.rstrip("\r") for line in ciphertext.strip().split("\n")]
    if lines[0] != AGE_ARMOR_HEADER or lines[-1] != AGE_ARMOR_FOOTER or len(lines) < 3:
        raise _invalid(
            "unit_secret.invalid",
            "ciphertext must be an ASCII-armoured age file "
            f"({AGE_ARMOR_HEADER} … {AGE_ARMOR_FOOTER})",
        )
    if not ciphertext.startswith(AGE_ARMOR_HEADER):
        raise _invalid("unit_secret.invalid", "ciphertext must start with the age armour header")
    if any(not _BASE64_LINE_RE.match(line) for line in lines[1:-1]):
        raise _invalid("unit_secret.invalid", "ciphertext armour body must be base64")


def _resolve_recipients(
    db: Session, workspace_id: UUID, recipient_ids: list[UUID]
) -> list[SecretRecipient]:
    distinct = list(dict.fromkeys(recipient_ids))
    if len(distinct) < MIN_RECIPIENTS:
        raise _invalid(
            "unit_secret.recipients",
            f"a secret needs at least {MIN_RECIPIENTS} distinct recipients",
        )
    rows = list(
        db.execute(
            select(SecretRecipient).where(
                SecretRecipient.workspace_id == workspace_id,
                SecretRecipient.id.in_(distinct),
            )
        ).scalars()
    )
    if len(rows) != len(distinct):
        raise SecretError(404, "secret_recipient.not_found", "recipient not found")
    if any(r.archived_at is not None for r in rows):
        raise _invalid("unit_secret.recipients", "every recipient must be active")
    order = {rid: i for i, rid in enumerate(distinct)}
    return sorted(rows, key=lambda r: order[r.id])


def add_secret(
    db: Session,
    *,
    workspace_id: UUID,
    unit: Unit,
    kind: str,
    label: str,
    ciphertext: str,
    recipient_ids: list[UUID],
    actor: units_service.Actor,
) -> tuple[UnitSecret, UnitSecret | None]:
    """Store one new version. Returns ``(secret, superseded_or_None)``."""
    if unit.workspace_id != workspace_id:
        raise SecretError(404, "unit.not_found", "unit not found")
    if kind not in SECRET_KINDS:
        raise _invalid("unit_secret.invalid", "unknown secret kind")
    label = label.strip()
    validate_ciphertext(ciphertext)
    recipients = _resolve_recipients(db, workspace_id, recipient_ids)

    previous = db.execute(
        select(UnitSecret)
        .where(
            UnitSecret.workspace_id == workspace_id,
            UnitSecret.unit_id == unit.id,
            UnitSecret.kind == kind,
            UnitSecret.label == label,
            UnitSecret.superseded_at.is_(None),
        )
        .with_for_update()
    ).scalar_one_or_none()
    now = utcnow()
    if previous is not None:
        # Retire first: the partial unique index allows one current row.
        previous.superseded_at = now
        db.flush()
    secret = UnitSecret(
        id=uuid.uuid4(),
        workspace_id=workspace_id,
        unit_id=unit.id,
        kind=kind,
        label=label,
        ciphertext=ciphertext,
        created_at=now,
        created_by=actor.user_id,
    )
    db.add(secret)
    db.flush()
    for r in recipients:
        db.add(
            UnitSecretRecipient(workspace_id=workspace_id, secret_id=secret.id, recipient_id=r.id)
        )
    if previous is not None:
        previous.superseded_by_id = secret.id
    db.flush()
    units_service.record_event(
        db,
        workspace_id=workspace_id,
        unit=unit,
        kind="secret_added",
        payload={"kind": kind, "label": label},
        actor=actor,
    )
    return secret, previous


def list_secrets(db: Session, *, workspace_id: UUID, unit_id: UUID) -> list[UnitSecret]:
    """Every version for the unit, newest first. Ciphertext stays deferred."""
    return list(
        db.execute(
            select(UnitSecret)
            .where(UnitSecret.workspace_id == workspace_id, UnitSecret.unit_id == unit_id)
            .order_by(UnitSecret.created_at.desc(), UnitSecret.id)
        ).scalars()
    )


def recipients_by_secret(
    db: Session, *, workspace_id: UUID, secret_ids: list[UUID]
) -> dict[UUID, list[SecretRecipient]]:
    if not secret_ids:
        return {}
    rows = db.execute(
        select(UnitSecretRecipient.secret_id, SecretRecipient)
        .join(SecretRecipient, SecretRecipient.id == UnitSecretRecipient.recipient_id)
        .where(
            UnitSecretRecipient.workspace_id == workspace_id,
            SecretRecipient.workspace_id == workspace_id,
            UnitSecretRecipient.secret_id.in_(secret_ids),
        )
        .order_by(SecretRecipient.created_at)
    ).all()
    out: dict[UUID, list[SecretRecipient]] = {sid: [] for sid in secret_ids}
    for secret_id, recipient in rows:
        out[secret_id].append(recipient)
    return out


def get_secret(
    db: Session, *, workspace_id: UUID, unit_id: UUID, secret_id: UUID, with_ciphertext: bool
) -> UnitSecret:
    stmt = select(UnitSecret).where(
        UnitSecret.id == secret_id,
        UnitSecret.workspace_id == workspace_id,
        UnitSecret.unit_id == unit_id,
    )
    if with_ciphertext:
        stmt = stmt.options(undefer(UnitSecret.ciphertext))
    row = db.execute(stmt).scalar_one_or_none()
    if row is None:
        raise SecretError(404, "unit_secret.not_found", "secret not found")
    return row


def fetch_ciphertext(
    db: Session, *, workspace_id: UUID, unit_id: UUID, secret_id: UUID
) -> tuple[UnitSecret, str]:
    """The ONE read of ``ciphertext``. The caller audits it."""
    row = get_secret(
        db, workspace_id=workspace_id, unit_id=unit_id, secret_id=secret_id, with_ciphertext=True
    )
    return row, row.ciphertext


def serialize_recipient(r: SecretRecipient) -> dict[str, Any]:
    return {
        "id": str(r.id),
        "name": r.name,
        "age_recipient": r.age_recipient,
        "added_by": str(r.created_by) if r.created_by else None,
        "created_at": r.created_at.isoformat() if r.created_at else None,
        "archived_at": r.archived_at.isoformat() if r.archived_at else None,
    }


def serialize_secret(s: UnitSecret, recipients: list[SecretRecipient]) -> dict[str, Any]:
    """Metadata only. There is deliberately no ciphertext key here."""
    return {
        "id": str(s.id),
        "unit_id": str(s.unit_id),
        "kind": s.kind,
        "label": s.label,
        "created_at": s.created_at.isoformat() if s.created_at else None,
        "created_by": str(s.created_by) if s.created_by else None,
        "superseded_at": s.superseded_at.isoformat() if s.superseded_at else None,
        "superseded_by_id": str(s.superseded_by_id) if s.superseded_by_id else None,
        "current": s.superseded_at is None,
        "recipients": [
            {
                "id": str(r.id),
                "name": r.name,
                "age_recipient": r.age_recipient,
                "archived": r.archived_at is not None,
            }
            for r in recipients
        ],
    }
