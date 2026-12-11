"""Mint and resolve universal object codes.

Workspace-scoped operations:

* :func:`mint_or_get` — idempotent get-or-create. Validates that the
  referenced entity lives in the caller's workspace *before* minting, so
  a foreign UUID is a 404 rather than a code pointing at another tenant's
  row.
* :func:`resolve` — the scan path. Normalises the typed/scanned string
  and looks it up within the workspace; anything else is a 404. A blank
  code resolves too — :func:`code_state` tells the two apart.
* :func:`mint_blank` / :func:`assign` — pre-printed stickers. A batch of
  codes is minted with no object; scanning one later binds it to an
  object, once (:func:`assign`). :func:`batch_codes` is what the printing
  side renders a batch from.

Writes `db.flush()`; the `get_db` dependency owns the commit.

Code format
-----------
Eight characters from `Crockford's base32
<https://www.crockford.com/base32.html>`_ alphabet — the digits plus the
uppercase letters minus ``I``, ``L``, ``O`` and ``U``. Three properties
matter here:

1. **Transcribable.** The excluded letters are exactly the ones people
   confuse with ``1`` and ``0``; ``U`` is dropped so a random draw cannot
   spell an obscenity. Someone reading a smudged label back over the
   phone has no ambiguous characters to guess at.
2. **Dense in a QR.** An all-uppercase-alphanumeric payload encodes in
   QR's alphanumeric mode rather than byte mode — roughly 45 bits per
   trio of characters instead of 8 bits per character — so the printed
   symbol stays small and scans from further away.
3. **Opaque.** The code is drawn from `secrets` (a CSPRNG), not derived
   from the row's UUID or a counter. Sequential or UUID-derived codes
   would leak object counts and let a scanner walk a workspace's ids;
   32**8 ≈ 1.1e12 possibilities with per-workspace scoping means guessing
   one is not a viable attack.

Codes are *not* secrets — a code appears on a label anyone in the
warehouse can photograph, and the resolver still requires an
authenticated session scoped to the owning workspace. The entropy buys
unguessability and collision-freedom, not confidentiality.
"""
from __future__ import annotations

import re
import secrets
import uuid
from datetime import datetime, timezone
from typing import Literal
from urllib.parse import urlsplit
from uuid import UUID

from fastapi import status
from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api._helpers import assert_polymorphic_in_workspace
from app.core.config import settings
from app.core.errors import ErrorCodes, raise_http
from app.domain.codes.models import CODE_MAX_LENGTH, ObjectCode
from app.domain.users.models import User
from app.domain.workspaces.models import Workspace

# Crockford base32: 0-9 plus A-Z minus I, L, O, U.
CROCKFORD_ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"

CODE_LENGTH = 8

# Crockford's canonical decode aliases: the letters that were removed
# because they look like digits map back onto those digits, so a person
# who reads "O" off a label and types the letter still lands on the right
# row. `U` has no digit twin and is simply not a valid character.
_DECODE_ALIASES = {"I": "1", "L": "1", "O": "0"}

# Separators a human or a scanner may introduce. Hyphens are the common
# hand-written grouping; whitespace shows up when a code is copied out of
# a wrapped line.
_STRIPPED_CHARS = " \t\r\n-_"

# Collisions are astronomically unlikely (32**8 per workspace), so this
# only ever runs once in practice. It exists so a pathological workspace
# — or a future shorter code length — degrades into a retry rather than a
# 500 from the unique index.
_MAX_MINT_ATTEMPTS = 8


def generate_code(length: int = CODE_LENGTH) -> str:
    """A fresh random code. CSPRNG-backed, uniform over the alphabet."""
    return "".join(secrets.choice(CROCKFORD_ALPHABET) for _ in range(length))


def normalize_code(raw: str) -> str:
    """Canonicalise a scanned or typed code for lookup.

    Upper-cases, drops grouping separators, and applies the Crockford
    decode aliases (``I``/``L`` → ``1``, ``O`` → ``0``). The result is
    what is stored, so a code that round-trips through a human is still
    found. Returns the empty string for input that normalises to nothing;
    callers treat that as "not found".
    """
    out = []
    for ch in raw.upper():
        if ch in _STRIPPED_CHARS:
            continue
        out.append(_DECODE_ALIASES.get(ch, ch))
    return "".join(out)


def _by_entity(
    db: Session, *, workspace_id: UUID, entity_type: str, entity_id: UUID
) -> ObjectCode | None:
    return db.execute(
        select(ObjectCode).where(
            ObjectCode.workspace_id == workspace_id,
            ObjectCode.entity_type == entity_type,
            ObjectCode.entity_id == entity_id,
        )
    ).scalar_one_or_none()


def mint_or_get(
    db: Session,
    *,
    ws: Workspace,
    entity_type: str,
    entity_id: UUID,
) -> tuple[ObjectCode, bool]:
    """Return this object's code, minting one on first request.

    Returns ``(row, created)`` so the caller can decide whether to write
    an audit row — re-reading an existing code is not a mutation.

    Raises 404 when ``entity_id`` names a row that does not exist in
    ``ws``. That check is load-bearing: without it a caller in workspace
    B could mint a code against workspace A's part id and then resolve
    it, turning the resolver into a cross-tenant existence oracle.
    """
    # Existence + workspace check first: never mint against a UUID we
    # have not proven belongs here.
    assert_polymorphic_in_workspace(db, entity_type, entity_id, ws.id)

    existing = _by_entity(
        db, workspace_id=ws.id, entity_type=entity_type, entity_id=entity_id
    )
    if existing is not None:
        return existing, False

    for _ in range(_MAX_MINT_ATTEMPTS):
        row = ObjectCode(
            workspace_id=ws.id,
            entity_type=entity_type,
            entity_id=entity_id,
            code=generate_code(),
        )
        try:
            # SAVEPOINT so a unique violation rolls back just this INSERT
            # and leaves the caller's transaction (and its audit row)
            # usable.
            with db.begin_nested():
                db.add(row)
                db.flush()
        except IntegrityError:
            # Two constraints can fire here. A concurrent mint for the
            # same object (uq_object_codes_ws_entity) means someone else
            # won — take their code. Otherwise it was a code collision;
            # draw again.
            existing = _by_entity(
                db, workspace_id=ws.id, entity_type=entity_type, entity_id=entity_id
            )
            if existing is not None:
                return existing, False
            continue
        return row, True

    # 409 rather than a 5xx: `core/errors.py` reserves 5xx for genuine
    # server faults, and this is a (vanishingly rare) conflict the caller
    # can resolve by retrying.
    raise_http(
        status.HTTP_409_CONFLICT,
        ErrorCodes.CODE_MINT_EXHAUSTED,
        "could not allocate a unique code; please retry",
    )


def resolve(db: Session, *, ws: Workspace, code: str) -> ObjectCode:
    """Look up the object a scanned code points at, or raise 404.

    Scoped to ``ws`` — a code minted in another workspace is
    indistinguishable from one that was never minted at all. A blank code
    of this workspace is returned too (``entity_id`` is None); callers
    branch on :func:`code_state`.
    """
    normalized = normalize_code(code)
    if not normalized or len(normalized) > CODE_MAX_LENGTH:
        # Bail before the query: an over-long string cannot match a
        # `varchar(CODE_MAX_LENGTH)` column, and answering it with the
        # same 404 keeps the not-found response uniform.
        raise_http(
            status.HTTP_404_NOT_FOUND,
            ErrorCodes.CODE_NOT_FOUND,
            "code not found",
        )

    row = db.execute(
        select(ObjectCode).where(
            ObjectCode.workspace_id == ws.id,
            ObjectCode.code == normalized,
        )
    ).scalar_one_or_none()
    if row is None:
        raise_http(
            status.HTTP_404_NOT_FOUND,
            ErrorCodes.CODE_NOT_FOUND,
            "code not found",
        )
    return row


# ---------------------------------------------------------------------------
# Blank codes — pre-printed stickers bound to an object later
# ---------------------------------------------------------------------------

# One roll is at most a few hundred labels; 600 is a full 6-across row run
# of 100 rows on the PCB roll. The cap bounds the INSERT and the print job.
BLANK_MINT_MAX = 600

CodeState = Literal["assigned", "unassigned"]

# A QR on a label encodes `{APP_BASE_URL}/c/{code}` (template_service.scan_url).
_SCAN_PATH = re.compile(r"^/c/([^/]+)/?$")
_CODE_CHARS = frozenset(CROCKFORD_ALPHABET)


def code_state(row: ObjectCode) -> CodeState:
    return "unassigned" if row.entity_id is None else "assigned"


def code_from_scan(raw: str) -> str | None:
    """The normalised code a scanner produced, or None when it is not one.

    Accepts a bare code (as typed or read off a DataMatrix) and the label
    QR's URL, ``{APP_BASE_URL}/c/{code}``. A URL on any other base is not
    ours (the printer is shared with another app) and returns None.
    """
    text_in = (raw or "").strip()
    if "/" in text_in:
        base = (settings().APP_BASE_URL or "").rstrip("/")
        if not text_in.lower().startswith(base.lower() + "/c/"):
            return None
        match = _SCAN_PATH.match(urlsplit(text_in[len(base):]).path)
        if match is None:
            return None
        text_in = match.group(1)
    normalized = normalize_code(text_in)
    if not normalized or len(normalized) > CODE_MAX_LENGTH:
        return None
    if not set(normalized) <= _CODE_CHARS:
        return None
    return normalized


def mint_blank(
    db: Session,
    *,
    ws: Workspace,
    count: int,
    label_kind: str,
    user: User | None,
) -> tuple[UUID, list[ObjectCode]]:
    """Mint ``count`` codes that name nothing yet, as one batch.

    Returns ``(batch_id, rows)``, rows ordered as :func:`batch_codes`. ``INSERT … ON CONFLICT DO
    NOTHING`` on ``uq_object_codes_ws_code`` makes a collision (with an
    existing code or a concurrent mint) cost a redraw, never a failed batch.
    ``user`` is accepted for symmetry with :func:`assign`; the actor of a
    mint is recorded in ``audit_log`` by the route.
    """
    if not 1 <= count <= BLANK_MINT_MAX:
        raise ValueError(f"count must be 1..{BLANK_MINT_MAX}")
    batch_id = uuid.uuid4()
    minted: list[str] = []
    for _ in range(_MAX_MINT_ATTEMPTS):
        wanted = count - len(minted)
        if wanted == 0:
            break
        drawn = {generate_code() for _ in range(wanted)}
        stmt = (
            pg_insert(ObjectCode)
            .values([
                {
                    "workspace_id": ws.id,
                    "code": code,
                    "batch_id": batch_id,
                    "label_kind": label_kind,
                }
                for code in drawn
            ])
            .on_conflict_do_nothing(constraint="uq_object_codes_ws_code")
            .returning(ObjectCode.code)
        )
        minted.extend(db.execute(stmt).scalars())
    if len(minted) != count:
        raise_http(
            status.HTTP_409_CONFLICT,
            ErrorCodes.CODE_MINT_EXHAUSTED,
            "could not allocate unique codes; please retry",
        )
    return batch_id, batch_codes(db, ws=ws, batch_id=batch_id)


def batch_codes(
    db: Session, *, ws: Workspace, batch_id: UUID, reload: bool = False
) -> list[ObjectCode]:
    """Every code of one blank batch, assigned or not — what a print run
    renders. Ordered by code so a reprint lays labels out identically.
    ``reload`` overwrites rows already in the session (after the bulk
    UPDATE of :func:`mark_printed`, which does not synchronise them)."""
    stmt = (
        select(ObjectCode)
        .where(ObjectCode.workspace_id == ws.id, ObjectCode.batch_id == batch_id)
        .order_by(ObjectCode.code)
    )
    if reload:
        stmt = stmt.execution_options(populate_existing=True)
    return list(db.execute(stmt).scalars())


def list_blank(
    db: Session,
    *,
    ws: Workspace,
    batch_id: UUID | None = None,
    state: CodeState | None = None,
    limit: int = BLANK_MINT_MAX,
) -> list[ObjectCode]:
    """Codes minted blank (they carry a batch), newest batch first."""
    stmt = select(ObjectCode).where(
        ObjectCode.workspace_id == ws.id, ObjectCode.batch_id.is_not(None)
    )
    if batch_id is not None:
        stmt = stmt.where(ObjectCode.batch_id == batch_id)
    if state == "unassigned":
        stmt = stmt.where(ObjectCode.entity_id.is_(None))
    elif state == "assigned":
        stmt = stmt.where(ObjectCode.entity_id.is_not(None))
    stmt = stmt.order_by(ObjectCode.created_at.desc(), ObjectCode.code).limit(limit)
    return list(db.execute(stmt).scalars())


def mark_printed(db: Session, *, ws: Workspace, code_ids: list[UUID]) -> int:
    """Stamp ``printed_at`` on codes of this workspace; the printing side
    calls it once the job was accepted. Returns the number stamped."""
    if not code_ids:
        return 0
    result = db.execute(
        update(ObjectCode)
        .where(ObjectCode.workspace_id == ws.id, ObjectCode.id.in_(code_ids))
        .values(printed_at=func.now())
        .execution_options(synchronize_session=False)
    )
    return result.rowcount or 0


def _raise_entity_has_code(existing: ObjectCode) -> None:
    raise_http(
        status.HTTP_409_CONFLICT,
        ErrorCodes.CODE_ENTITY_HAS_CODE,
        "this object already has a code",
        existing_code=existing.code,
    )


def assign(
    db: Session,
    *,
    ws: Workspace,
    code: str,
    entity_type: str,
    entity_id: UUID,
    user: User | None,
) -> ObjectCode:
    """Bind a blank code to an object of this workspace, once.

    404 for an unknown / foreign code or entity. 409
    ``code.already_assigned`` when the code already names an object — also
    the answer for the loser of two concurrent assigns, because the UPDATE
    only matches a row whose ``entity_id`` is still NULL. 409
    ``code.entity_has_code`` (with ``existing_code``) when the object
    already carries a code: one code per object, forever.
    """
    assert_polymorphic_in_workspace(db, entity_type, entity_id, ws.id)
    row = resolve(db, ws=ws, code=code)
    if row.entity_id is not None:
        raise_http(
            status.HTTP_409_CONFLICT,
            ErrorCodes.CODE_ALREADY_ASSIGNED,
            "this code is already assigned",
        )
    existing = _by_entity(
        db, workspace_id=ws.id, entity_type=entity_type, entity_id=entity_id
    )
    if existing is not None:
        _raise_entity_has_code(existing)
    try:
        with db.begin_nested():
            won = db.execute(
                update(ObjectCode)
                .where(ObjectCode.id == row.id, ObjectCode.entity_id.is_(None))
                .values(
                    entity_type=entity_type,
                    entity_id=entity_id,
                    assigned_at=datetime.now(timezone.utc),
                    assigned_by=user.id if user is not None else None,
                )
                .returning(ObjectCode.id)
                .execution_options(synchronize_session=False)
            ).scalar_one_or_none()
    except IntegrityError:
        # uq_object_codes_ws_entity: a concurrent mint/assign gave the
        # object a code first.
        existing = _by_entity(
            db, workspace_id=ws.id, entity_type=entity_type, entity_id=entity_id
        )
        if existing is None:
            raise
        _raise_entity_has_code(existing)
    if won is None:
        raise_http(
            status.HTTP_409_CONFLICT,
            ErrorCodes.CODE_ALREADY_ASSIGNED,
            "this code is already assigned",
        )
    db.refresh(row)
    return row
