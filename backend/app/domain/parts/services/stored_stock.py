"""Stored distributor and assembly stock as structured data (edaflow SM-022).

Providers store stock as display rows, like prices (`stored_prices.py`):
DigiKey and Mouser write `In stock (qty)` — the distributor's shelf — and
JLCPCB writes `jlcpcb:Assembly stock (qty)` — what JLC's assembly service
holds. Neither is the owner's own stock, which is the ledger
(`domain/stock/service.py`) and is never read or written here.

Two answers per part, both from stored rows only (no provider call):

* `provider_stock`: `[{provider, source, kind, quantity, refreshed_at}]`.
  `kind` is `distributor` (DigiKey/Mouser shelf stock) or `assembly`
  (JLC's assembly stock). `quantity` is null when the stored value is not
  a plain whole number; the stored text is then in `raw`, never guessed.
* `jlc`: `{code, library_type, assembly_stock, min_order_qty,
  attrition_qty, source_url, refreshed_at}` for a part linked to JLCPCB,
  else None. `code` is the link's C-number.

`refreshed_at` follows `stored_prices`: a secondary's link
`last_refresh_at`, the part's own `last_refresh_at` for primary rows, and
the newest row's `updated_at` when neither is stamped.
"""
from __future__ import annotations

import re
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select

from app.domain.custom_fields.models import CustomField
from app.domain.parts.models import Part, PartProviderLink
from app.domain.parts.provider_fields import KNOWN_PROVIDER_NAMES

__all__ = ["JLC_PROVIDER", "stored_stock_for_parts"]

JLC_PROVIDER = "jlcpcb"

_STOCK_KINDS = {"In stock (qty)": "distributor", "Assembly stock (qty)": "assembly"}
_JLC_FIELDS = {
    "JLC P/N": "code",
    "Library type": "library_type",
    "Assembly stock (qty)": "assembly_stock",
    "Minimum order (qty)": "min_order_qty",
    "Attrition (qty)": "attrition_qty",
    "source_url": "source_url",
}
_COUNT_FIELDS = {"assembly_stock", "min_order_qty", "attrition_qty"}
_KEYS = sorted(set(_STOCK_KINDS) | set(_JLC_FIELDS))
_KEY = re.compile(
    r"^(?:(?P<ns>" + "|".join(KNOWN_PROVIDER_NAMES) + r"):)?(?P<key>"
    + "|".join(re.escape(k) for k in _KEYS)
    + r")$"
)
#: `12345`, `12 345`, `12,345`, `12.345` — a whole count, grouped or not.
_QTY = re.compile(r"^\d{1,3}(?:[ ,. ]\d{3})+$|^\d+$")


def parse_quantity(value: str | None) -> int | None:
    """A stored count as an int; None when it is not plainly one."""
    text = (value or "").strip()
    if not _QTY.match(text):
        return None
    return int(re.sub(r"\D", "", text))


def _iso(stamp: datetime | None) -> str | None:
    return stamp.astimezone(UTC).isoformat() if stamp else None


def stored_stock_for_parts(
    db, ws_id, part_ids: Sequence
) -> tuple[dict[Any, list[dict]], dict[Any, dict | None]]:
    """`(provider_stock, jlc)` maps, keyed by part id, in three queries."""
    stock: dict[Any, list[dict]] = {pid: [] for pid in part_ids}
    jlc: dict[Any, dict | None] = {pid: None for pid in part_ids}
    if not part_ids:
        return stock, jlc

    rows = db.execute(
        select(
            CustomField.object_id, CustomField.key, CustomField.value,
            CustomField.provider, CustomField.updated_at,
        ).where(
            CustomField.workspace_id == ws_id,
            CustomField.object_type == "part",
            CustomField.object_id.in_(part_ids),
            CustomField.archived_at.is_(None),
            CustomField.key.like("%(qty)")
            | CustomField.key.in_([f"{JLC_PROVIDER}:{k}" for k in _JLC_FIELDS]),
        )
    ).all()
    links = {
        (r.part_id, r.provider): r for r in db.execute(
            select(
                PartProviderLink.part_id, PartProviderLink.provider,
                PartProviderLink.external_id, PartProviderLink.source_url,
                PartProviderLink.last_refresh_at,
            ).where(
                PartProviderLink.workspace_id == ws_id,
                PartProviderLink.part_id.in_(part_ids),
                PartProviderLink.archived_at.is_(None),
            )
        ).all()
    }
    parts = {
        r.id: r for r in db.execute(
            select(Part.id, Part.linked_provider, Part.last_refresh_at).where(
                Part.workspace_id == ws_id, Part.id.in_(part_ids),
            )
        ).all()
    } if rows else {}

    jlc_rows: dict[Any, dict[str, Any]] = {}
    for row in rows:
        m = _KEY.match(row.key or "")
        part = parts.get(row.object_id)
        if not m or part is None:
            continue
        ns, key = m.group("ns"), m.group("key")
        if ns == JLC_PROVIDER and key in _JLC_FIELDS:
            entry = jlc_rows.setdefault(row.object_id, {"_newest": None})
            entry[_JLC_FIELDS[key]] = row.value
            if row.updated_at and (entry["_newest"] is None or row.updated_at > entry["_newest"]):
                entry["_newest"] = row.updated_at
        kind = _STOCK_KINDS.get(key)
        if kind is None:
            continue
        source = "secondary" if ns else "primary"
        provider = ns or row.provider or part.linked_provider
        link = links.get((row.object_id, provider))
        if source == "primary":
            stamp = part.last_refresh_at
        else:
            stamp = link.last_refresh_at if link else None
        quantity = parse_quantity(row.value)
        item = {
            "provider": provider,
            "source": source,
            "kind": kind,
            "quantity": quantity,
            "refreshed_at": _iso(stamp or row.updated_at),
        }
        if quantity is None:
            item["raw"] = (row.value or "")[:80]
        stock[row.object_id].append(item)

    for pid in part_ids:
        link = links.get((pid, JLC_PROVIDER))
        found = jlc_rows.get(pid)
        if link is None and found is None:
            continue
        found = found or {"_newest": None}
        out = {
            "code": (link.external_id if link and link.external_id else found.get("code")),
            "library_type": found.get("library_type"),
            "source_url": (
                link.source_url if link and link.source_url else found.get("source_url")
            ),
            "refreshed_at": _iso((link.last_refresh_at if link else None) or found["_newest"]),
        }
        for field in sorted(_COUNT_FIELDS):
            out[field] = parse_quantity(found.get(field))
        jlc[pid] = out

    for entries in stock.values():
        entries.sort(key=lambda e: (e["kind"], e["provider"] or ""))
    return stock, jlc
