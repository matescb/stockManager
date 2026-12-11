"""`parts.part_type` is derived from the provider link — keep it that way.

`part_type` was written once, at creation, and never again. Three
creation paths set it (`services/provider_import.py` → `linked`,
`projects/bom_import.py` → `local`, the REST create route → whatever the
payload asked for), and nothing maintained it afterwards. Meanwhile
`linked_provider` moves on its own: the refresh route sets it when a
primary lookup hits, and the unlink PATCH clears it. The two drifted
apart, and since the UI pill renders the raw column, provider-backed
parts told the operator they were manual ones.

So `linked` vs `local` is not an independent fact — it is a reading of
the part's provider links, and this module is where that reading happens.
A part is `linked` when ANY distributor knows it: the primary
(`linked_provider`) or a secondary (an active `part_provider_links` row).
Owner's rule (2026-11-28): a part with an MPN must be buyable from Mouser
or DigiKey, and the pill is how he checks. A part only DigiKey sells, in
a Mouser-primary workspace, is linked and buyable; reading the primary
alone showed it as `local`. Deriving the TYPE from a secondary link
writes no identity column — ADR-0031's rule that a secondary never owns
the part's manufacturer / mpn / description is untouched. Both
transitions call `sync_part_type_and_log`, which also writes the audit
row, so a route never re-derives the rule or the comment format.

Create reads it too (#924). Both create doors (REST `POST /api/parts`,
MCP `create_part`) go through `services/create_part.py`, which calls
`sync_part_type_with_link` once link-on-create has run: a `linked`
request with nothing to link it to (no MPN entered, no provider
configured) is stored `local`, and a `local` request that link-on-create
linked is stored `linked`. That call writes no `part.type_synced` row —
the part did not exist before the request, so there is no transition to
record; `part.created` is the row. Before this, the requested value was
stored as-is and a `linked` part with no provider could re-drift after
migration 0080 cleaned the bucket.

`meta` and `sub_assembly` are the exception, and deliberately so: they
are roles the user declared (an interchangeable group, a thing you
build), not statements about where the data came from. A meta-part with
an MPN can be refreshed from a provider — that describes its metadata,
not what it is — so a link event must leave those two alone. See
`docs/domain/parts.md` for the table of all four values.
"""
from __future__ import annotations

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.domain.audit.service import log_ids as audit_log_ids
from app.domain.parts.models import Part, PartProviderLink
from app.domain.users.models import User
from app.domain.workspaces.models import Workspace

#: The two values this module owns. Everything else is user-declared.
DERIVED_PART_TYPES = ("linked", "local")


def has_provider_link(db: Session | None, part: Part) -> bool:
    """Whether any distributor knows this part: primary or secondary.

    Flushes first: the session runs with `autoflush=False`, and both
    callers that drop a link (`delete_link`, the unlink PATCH) leave the
    DELETE pending.
    """
    if (part.linked_provider or "").strip():
        return True
    if db is None:
        return False
    db.flush()
    return db.execute(
        select(PartProviderLink.id)
        .where(PartProviderLink.workspace_id == part.workspace_id)
        .where(PartProviderLink.part_id == part.id)
        .where(PartProviderLink.archived_at.is_(None))
        .limit(1)
    ).first() is not None


def sync_part_type_with_link(part: Part, db: Session | None = None) -> bool:
    """Re-derive `part.part_type` from the part's provider links.

    Without `db` only the primary (`linked_provider`) is read; every
    production caller passes `db` so secondary links count too.

    Mutates `part` in place (it is an ORM row mid-transaction, so the
    caller's session already owns it) and returns whether the value
    actually changed — callers use that to decide whether there is
    anything to audit.
    """
    if part.part_type not in DERIVED_PART_TYPES:
        return False

    desired = "linked" if has_provider_link(db, part) else "local"
    if part.part_type == desired:
        return False

    part.part_type = desired
    return True


def sync_part_type_and_log(
    db: Session,
    *,
    ws: Workspace,
    user: User | None,
    part: Part,
    request_id: str | None = None,
) -> bool:
    """`sync_part_type_with_link` plus the audit row, in one call.

    Returns whether the type changed. Nothing is written when it didn't:
    a re-refresh of an already-linked part is not a change and must not
    leave a trail saying it was.

    The action is `part.type_synced`, not `part.updated`, because this is
    a *derived* change the server made — not the edit the user asked for.
    The unlink PATCH writes its own `part.updated` in the same
    transaction, and collapsing the two would leave one request with two
    rows under one action, which every "latest row for this action"
    reader in the codebase assumes cannot happen.

    The comment names the field and its transition and nothing else —
    both values are fixed vocabulary, so no user or provider data can
    reach `audit_log.comment` through here.
    """
    return sync_part_type_and_log_ids(
        db,
        ws_id=ws.id,
        user_id=user.id if user else None,
        part=part,
        request_id=request_id,
    )


def sync_part_type_and_log_ids(
    db: Session,
    *,
    ws_id: UUID,
    user_id: UUID | None,
    part: Part,
    request_id: str | None = None,
) -> bool:
    """`sync_part_type_and_log` for a caller that holds ids, not ORM rows.

    Same row, same rules. The split exists for the same reason
    `audit/service.py` has `log` and `log_ids`: the provider refresh is
    now a domain service (`services/provider_refresh.py`) called from a
    route AND from the `provider-refresh` job, and the job has no `User`
    to thread through for the sake of reading `.id` off it.
    """
    if part.workspace_id != ws_id:
        # Both route callers hand over a part already scoped by
        # `_get_part`, and the job scopes its own query. This is the
        # guard for the next one: the audit row would otherwise be filed
        # under a workspace that doesn't own the part.
        raise ValueError("part_type sync: part does not belong to this workspace")

    previous = part.part_type
    if not sync_part_type_with_link(part, db):
        return False

    audit_log_ids(
        db,
        workspace_id=ws_id,
        user_id=user_id,
        action="part.type_synced",
        target_type="part",
        target_ids=[part.id],
        comment=f"part_type: {previous}→{part.part_type}",
        request_id=request_id,
    )
    return True
