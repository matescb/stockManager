"""ABCL — the as-built configuration list of a unit (ADR-0038).

:func:`build` reads a unit and everything it contains, recursively, into
one deterministic document: a ``header`` and a flat, depth-first
``items`` list (the root first, then each child subtree in sibling
order). It is a READ over the unit cache, identifiers and the event log;
it writes nothing.

:func:`take_snapshot` freezes that document into ``unit_abcl_snapshots``
(alembic 0102, immutable); :func:`diff` compares two documents — two
snapshots, or a snapshot and the live tree — by ``unit_id``.

Secrets never appear: an item carries ``secrets_count`` (the number of
``secret_added`` events) and nothing else about them.

Every query filters by workspace.
"""

from __future__ import annotations

import csv
import io
import json
from collections import defaultdict
from typing import Any
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.errors import ErrorCodes
from app.core.time import utcnow
from app.domain.parts.models import Part
from app.domain.units import service as units_service
from app.domain.units.models import Unit, UnitAbclSnapshot, UnitEvent, UnitIdentifier
from app.domain.users.models import User

# Fields compared per item by :func:`diff`, in report order.
DIFF_FIELDS: tuple[str, ...] = (
    "parent_unit_id",
    "depth",
    "kind",
    "part",
    "serial",
    "hw_revision",
    "state",
    "fw_version",
    "fw_image_sha256",
    "identifiers",
    "modifications",
    "secrets_count",
)
_FW_FIELDS = ("fw_version", "fw_image_sha256")
# Payload keys a modification's human text may sit under, in preference order.
_TEXT_KEYS = ("text", "description", "summary", "comment")

CSV_COLUMNS: tuple[str, ...] = (
    "depth",
    "serial",
    "kind",
    "part_name",
    "mpn",
    "manufacturer",
    "hw_revision",
    "state",
    "fw_version",
    "fw_image_sha256",
    "identifiers",
    "installed_since",
    "modifications",
    "secrets_count",
    "unit_id",
    "parent_unit_id",
)


def _sid(value: Any) -> str | None:
    return None if value is None else str(value)


def _iso(value: Any) -> str | None:
    return None if value is None else value.isoformat()


# --- the tree ----------------------------------------------------------------


def _subtree(db: Session, *, workspace_id: UUID, root: Unit) -> list[Unit]:
    """The root and every unit contained in it, level by level."""
    found: dict[UUID, Unit] = {root.id: root}
    frontier = [root.id]
    for _ in range(units_service.MAX_CONTAINMENT_DEPTH):
        if not frontier:
            break
        rows = db.execute(
            select(Unit).where(
                Unit.workspace_id == workspace_id, Unit.parent_unit_id.in_(frontier)
            )
        ).scalars()
        frontier = []
        for row in rows:
            if row.id not in found:
                found[row.id] = row
                frontier.append(row.id)
    return list(found.values())


def _parts(db: Session, workspace_id: UUID, ids: set[UUID]) -> dict[UUID, Part]:
    if not ids:
        return {}
    rows = db.execute(
        select(Part).where(Part.workspace_id == workspace_id, Part.id.in_(ids))
    ).scalars()
    return {p.id: p for p in rows}


def _identifiers(db: Session, workspace_id: UUID, ids: list[UUID]) -> dict[UUID, list]:
    out: dict[UUID, list] = defaultdict(list)
    rows = db.execute(
        select(UnitIdentifier)
        .where(UnitIdentifier.workspace_id == workspace_id, UnitIdentifier.unit_id.in_(ids))
        .order_by(UnitIdentifier.kind, UnitIdentifier.value)
    ).scalars()
    for row in rows:
        out[row.unit_id].append({"kind": row.kind, "value": row.value})
    return out


def _events(db: Session, workspace_id: UUID, ids: list[UUID]) -> list[UnitEvent]:
    return list(
        db.execute(
            select(UnitEvent)
            .where(
                UnitEvent.workspace_id == workspace_id,
                UnitEvent.unit_id.in_(ids),
                UnitEvent.kind.in_(("modification", "installed")),
            )
            .order_by(UnitEvent.seq)
        ).scalars()
    )


def _secret_counts(db: Session, workspace_id: UUID, ids: list[UUID]) -> dict[UUID, int]:
    rows = db.execute(
        select(UnitEvent.unit_id, func.count())
        .where(
            UnitEvent.workspace_id == workspace_id,
            UnitEvent.unit_id.in_(ids),
            UnitEvent.kind == "secret_added",
        )
        .group_by(UnitEvent.unit_id)
    ).all()
    return {r[0]: int(r[1]) for r in rows}


def _user_names(db: Session, ids: set[UUID]) -> dict[UUID, str]:
    if not ids:
        return {}
    rows = db.execute(select(User.id, User.name).where(User.id.in_(ids))).all()
    return {r.id: r.name for r in rows}


def _modification_text(payload: dict[str, Any]) -> str:
    for key in _TEXT_KEYS:
        value = payload.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return json.dumps(payload, sort_keys=True, default=str)


def _part_ref(part: Part | None, part_id: UUID | None) -> dict[str, Any]:
    return {
        "id": _sid(part_id),
        "name": part.name if part else None,
        "mpn": part.mpn if part else None,
        "manufacturer": part.manufacturer if part else None,
    }


def _history(
    db: Session, workspace_id: UUID, units: list[Unit]
) -> tuple[dict[UUID, list], dict[UUID, str | None]]:
    """Per unit: its modification list, and when it was installed in its
    CURRENT parent (the last ``installed`` event, if it has a parent)."""
    events = _events(db, workspace_id, [u.id for u in units])
    names = _user_names(db, {e.actor_user_id for e in events if e.actor_user_id})
    mods: dict[UUID, list] = defaultdict(list)
    installed: dict[UUID, str | None] = {}
    for e in events:
        if e.kind == "installed":
            installed[e.unit_id] = _iso(e.occurred_at)
            continue
        mods[e.unit_id].append(
            {
                "occurred_at": _iso(e.occurred_at),
                "text": _modification_text(e.payload or {}),
                "by": {
                    "user_id": _sid(e.actor_user_id),
                    "name": names.get(e.actor_user_id),
                    "token_id": _sid(e.actor_token_id),
                    "station": e.station,
                },
            }
        )
    by_parent = {u.id: installed.get(u.id) if u.parent_unit_id else None for u in units}
    return mods, by_parent


def build(
    db: Session, *, workspace_id: UUID, unit: Unit, generated_by: User | None
) -> dict[str, Any]:
    """The live ABCL of ``unit``: a header plus the depth-first item list."""
    if unit.workspace_id != workspace_id:
        raise units_service.UnitError(404, "unit.not_found", "unit not found")
    units = _subtree(db, workspace_id=workspace_id, root=unit)
    ids = [u.id for u in units]
    parts = _parts(db, workspace_id, {u.part_id for u in units if u.part_id})
    codes = units_service.codes_for(db, workspace_id=workspace_id, unit_ids=ids)
    idents = _identifiers(db, workspace_id, ids)
    secrets = _secret_counts(db, workspace_id, ids)
    mods, installed_since = _history(db, workspace_id, units)

    def item(u: Unit, depth: int) -> dict[str, Any]:
        return {
            "unit_id": str(u.id),
            "parent_unit_id": None if depth == 0 else _sid(u.parent_unit_id),
            "depth": depth,
            "serial": codes.get(u.id),
            "kind": u.kind,
            "part": _part_ref(parts.get(u.part_id), u.part_id),
            "hw_revision": u.hw_revision,
            "state": u.state,
            "fw_version": u.fw_version,
            "fw_image_sha256": u.fw_image_sha256,
            "identifiers": idents.get(u.id, []),
            "modifications": mods.get(u.id, []),
            "installed_since": None if depth == 0 else installed_since.get(u.id),
            "secrets_count": secrets.get(u.id, 0),
        }

    children: dict[UUID, list[Unit]] = defaultdict(list)
    for u in units:
        if u.id != unit.id and u.parent_unit_id is not None:
            children[u.parent_unit_id].append(u)

    def order(u: Unit) -> tuple:
        part = parts.get(u.part_id)
        return (u.kind, (part.name if part else "").lower(), codes.get(u.id) or "", str(u.id))

    items: list[dict[str, Any]] = []
    stack: list[tuple[Unit, int]] = [(unit, 0)]
    while stack:
        current, depth = stack.pop()
        items.append(item(current, depth))
        for child in sorted(children.get(current.id, []), key=order, reverse=True):
            stack.append((child, depth + 1))

    root_part = parts.get(unit.part_id)
    return {
        "header": {
            "unit_id": str(unit.id),
            "serial": codes.get(unit.id),
            "kind": unit.kind,
            "part": _part_ref(root_part, unit.part_id),
            "generated_at": utcnow().isoformat(),
            "generated_by": {
                "user_id": _sid(generated_by.id) if generated_by else None,
                "name": generated_by.name if generated_by else None,
            },
            "item_count": len(items),
        },
        "items": items,
    }


# --- downloads -------------------------------------------------------------------

# A cell starting with one of these is read as a formula by Excel /
# LibreOffice. fw_version arrives from bench stations, part names from
# distributors: never trusted to be inert.
_FORMULA_LEADERS = frozenset("=+-@\t\r")


def _csv_safe(value: Any) -> Any:
    """Prefix ``'`` to a string cell a spreadsheet would run as a formula."""
    if isinstance(value, str) and value[:1] in _FORMULA_LEADERS:
        return f"'{value}"
    return value


def to_csv(document: dict[str, Any]) -> str:
    """One row per item, depth-first; identifiers as ``kind=value; …``.

    Every string cell goes through :func:`_csv_safe`.
    """
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=list(CSV_COLUMNS), lineterminator="\n")
    writer.writeheader()
    for it in document.get("items", []):
        part = it.get("part") or {}
        row = {
            "depth": it["depth"],
            "serial": it.get("serial") or "",
            "kind": it["kind"],
            "part_name": part.get("name") or "",
            "mpn": part.get("mpn") or "",
            "manufacturer": part.get("manufacturer") or "",
            "hw_revision": it.get("hw_revision") or "",
            "state": it["state"],
            "fw_version": it.get("fw_version") or "",
            "fw_image_sha256": it.get("fw_image_sha256") or "",
            "identifiers": "; ".join(
                f"{i['kind']}={i['value']}" for i in it.get("identifiers", [])
            ),
            "installed_since": it.get("installed_since") or "",
            "modifications": " | ".join(
                f"{(m.get('occurred_at') or '')[:10]} {m['text']}"
                for m in it.get("modifications", [])
            ),
            "secrets_count": it.get("secrets_count", 0),
            "unit_id": it["unit_id"],
            "parent_unit_id": it.get("parent_unit_id") or "",
        }
        writer.writerow({k: _csv_safe(v) for k, v in row.items()})
    return buf.getvalue()


# --- snapshots -------------------------------------------------------------------


def list_snapshots(db: Session, *, workspace_id: UUID, unit_id: UUID) -> list[UnitAbclSnapshot]:
    return list(
        db.execute(
            select(UnitAbclSnapshot)
            .where(
                UnitAbclSnapshot.workspace_id == workspace_id,
                UnitAbclSnapshot.unit_id == unit_id,
            )
            .order_by(UnitAbclSnapshot.version.desc())
        ).scalars()
    )


def get_snapshot(
    db: Session, *, workspace_id: UUID, unit_id: UUID, version: int
) -> UnitAbclSnapshot:
    row = db.execute(
        select(UnitAbclSnapshot).where(
            UnitAbclSnapshot.workspace_id == workspace_id,
            UnitAbclSnapshot.unit_id == unit_id,
            UnitAbclSnapshot.version == version,
        )
    ).scalar_one_or_none()
    if row is None:
        raise units_service.UnitError(
            404, ErrorCodes.UNIT_ABCL_SNAPSHOT_NOT_FOUND, "snapshot not found"
        )
    return row


def take_snapshot(
    db: Session, *, workspace_id: UUID, unit: Unit, reason: str | None, user: User | None
) -> UnitAbclSnapshot:
    """Freeze the live ABCL as the unit's next version.

    The unit row is locked FOR UPDATE first, so two concurrent snapshots of
    one unit serialise and get consecutive versions; the unique
    (unit_id, version) constraint backs that up.
    """
    db.execute(
        select(Unit.id)
        .where(Unit.id == unit.id, Unit.workspace_id == workspace_id)
        .with_for_update()
    )
    latest = db.execute(
        select(func.max(UnitAbclSnapshot.version)).where(
            UnitAbclSnapshot.workspace_id == workspace_id,
            UnitAbclSnapshot.unit_id == unit.id,
        )
    ).scalar_one()
    row = UnitAbclSnapshot(
        workspace_id=workspace_id,
        unit_id=unit.id,
        version=(latest or 0) + 1,
        content=build(db, workspace_id=workspace_id, unit=unit, generated_by=user),
        reason=reason,
        created_at=utcnow(),
        created_by=user.id if user else None,
    )
    db.add(row)
    db.flush()
    return row


# --- diff ------------------------------------------------------------------------


def _summary(it: dict[str, Any]) -> dict[str, Any]:
    part = it.get("part") or {}
    return {
        "unit_id": it["unit_id"],
        "serial": it.get("serial"),
        "kind": it.get("kind"),
        "part_name": part.get("name"),
        "parent_unit_id": it.get("parent_unit_id"),
        "depth": it.get("depth"),
    }


def diff(old: dict[str, Any], new: dict[str, Any]) -> dict[str, Any]:
    """Items added, removed and changed between two ABCL documents.

    Matched by ``unit_id``. ``fw_changes`` repeats the firmware part of
    ``changed`` in a flat shape, because "what firmware moved" is the
    question asked most after a service visit. Pure.
    """
    before = {it["unit_id"]: it for it in old.get("items", [])}
    after = {it["unit_id"]: it for it in new.get("items", [])}
    added = [_summary(it) for uid, it in after.items() if uid not in before]
    removed = [_summary(it) for uid, it in before.items() if uid not in after]
    changed: list[dict[str, Any]] = []
    fw_changes: list[dict[str, Any]] = []
    for uid, now in after.items():
        was = before.get(uid)
        if was is None:
            continue
        changes = {
            f: {"from": was.get(f), "to": now.get(f)}
            for f in DIFF_FIELDS
            if was.get(f) != now.get(f)
        }
        if not changes:
            continue
        changed.append({"unit_id": uid, "serial": now.get("serial"), "changes": changes})
        if any(f in changes for f in _FW_FIELDS):
            fw_changes.append(
                {
                    "unit_id": uid,
                    "serial": now.get("serial"),
                    "from": {f: was.get(f) for f in _FW_FIELDS},
                    "to": {f: now.get(f) for f in _FW_FIELDS},
                }
            )
    return {"added": added, "removed": removed, "changed": changed, "fw_changes": fw_changes}
