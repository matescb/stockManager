"""Read-only MCP tool for units: the as-built configuration list (ADR-0038).

`get_unit_abcl` returns the same document as `GET /api/units/{id}/abcl`
(or a frozen snapshot of it), built by `domain/units/abcl.py`. Secrets
never appear in it — only a per-item `secrets_count`.
"""
from __future__ import annotations

from typing import Any

from app.core.errors import ErrorCodes, raise_http
from app.domain.codes import service as codes_service
from app.domain.units import abcl as abcl_service
from app.domain.units import service as units_service
from app.domain.units.models import Unit
from app.mcp.principal import Caller
from app.mcp.tools._registry import tool
from app.mcp.tools._shared import _as_uuid


def _resolve_unit(caller: Caller, ref: str) -> Unit:
    """A unit in this workspace by id or by its serial (object code)."""
    parsed = _as_uuid(ref)
    try:
        if parsed is not None:
            return units_service.get_unit(caller.db, workspace_id=caller.ws.id, unit_id=parsed)
        row = codes_service.resolve(caller.db, ws=caller.ws, code=ref)
        if row.entity_type != "unit":
            raise units_service.UnitError(404, ErrorCodes.UNIT_NOT_FOUND, "unit not found")
        return units_service.get_unit(
            caller.db, workspace_id=caller.ws.id, unit_id=row.entity_id
        )
    except units_service.UnitError as exc:
        raise_http(exc.status, exc.code, f"no unit in this workspace matching {ref!r}")


@tool()
def get_unit_abcl(
    caller: Caller, unit_id_or_serial: str, snapshot_version: int | None = None
) -> dict[str, Any]:
    """The as-built configuration list (ABCL) of a unit — usually a device.

    Args:
        unit_id_or_serial: The unit's id, or its serial (the code on its
            label; case and dashes are ignored).
        snapshot_version: A frozen snapshot's version (1..n) instead of the
            live tree. Omit for the live list.

    Returns `header` (`unit_id`, `serial`, `kind`, `part`, `generated_at`,
    `generated_by`, `item_count`) and `items`: the unit and everything
    installed in it, recursively, depth-first (`depth` 0 is the unit
    itself, then each child subtree). Each item has `unit_id`,
    `parent_unit_id`, `serial`, `kind`, `part` {name, mpn, manufacturer},
    `hw_revision`, `state`, `fw_version`, `fw_image_sha256`,
    `identifiers` [{kind, value}], `modifications` [{occurred_at, text,
    by}], `installed_since` and `secrets_count`. With `snapshot_version`
    the answer also carries `snapshot` {version, reason, created_at}.
    """
    unit = _resolve_unit(caller, unit_id_or_serial)
    if snapshot_version is None:
        return abcl_service.build(
            caller.db, workspace_id=caller.ws.id, unit=unit, generated_by=caller.user
        )
    try:
        row = abcl_service.get_snapshot(
            caller.db, workspace_id=caller.ws.id, unit_id=unit.id, version=snapshot_version
        )
    except units_service.UnitError as exc:
        raise_http(exc.status, exc.code, exc.message)
    return {
        **row.content,
        "snapshot": {
            "version": row.version,
            "reason": row.reason,
            "created_at": row.created_at.isoformat(),
        },
    }


__all__ = ["get_unit_abcl"]
