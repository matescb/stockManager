"""Unit search — the one query behind ``GET /api/units`` and MCP ``search_units``.

``q`` matches the exact (normalised) code, an identifier value (ILIKE),
``hw_revision``, ``note`` or ``fw_version``. Always workspace-filtered.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.domain.codes import service as codes_service
from app.domain.codes.models import ObjectCode
from app.domain.units.models import Unit, UnitIdentifier

FILTER_COLUMNS = (
    "state",
    "kind",
    "part_id",
    "place_id",
    "storage_location_id",
    "parent_unit_id",
)


def search_units(
    db: Session,
    *,
    workspace_id: UUID,
    filters: dict[str, Any],
    q: str | None = None,
    archived: bool = False,
    limit: int = 200,
) -> list[Unit]:
    stmt = select(Unit).where(Unit.workspace_id == workspace_id)
    stmt = stmt.where(Unit.archived_at.is_not(None) if archived else Unit.archived_at.is_(None))
    for name in FILTER_COLUMNS:
        value = filters.get(name)
        if value is not None:
            stmt = stmt.where(getattr(Unit, name) == value)
    if q:
        like = f"%{q}%"
        code_hit = select(ObjectCode.entity_id).where(
            ObjectCode.workspace_id == workspace_id,
            ObjectCode.entity_type == "unit",
            ObjectCode.code == codes_service.normalize_code(q),
        )
        ident_hit = select(UnitIdentifier.unit_id).where(
            UnitIdentifier.workspace_id == workspace_id, UnitIdentifier.value.ilike(like)
        )
        stmt = stmt.where(
            or_(
                Unit.id.in_(code_hit),
                Unit.id.in_(ident_hit),
                Unit.hw_revision.ilike(like),
                Unit.note.ilike(like),
                Unit.fw_version.ilike(like),
            )
        )
    return list(db.execute(stmt.order_by(Unit.created_at.desc()).limit(limit)).scalars())
