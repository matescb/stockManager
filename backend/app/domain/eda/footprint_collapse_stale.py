"""What goes stale when `footprint-collapse` moves a part off a footprint.

Two things are tied to the OLD footprint and stop applying to the part:

* fitted 3D placements — `eda_footprint_models.placement` on the old
  footprint's model links (the canonical footprint carries its own);
* pin/pad acceptances — `pin_pad_acceptances` rows recorded for the part
  against the old footprint's file hash.

Both are listed, never changed: the placement belongs to a footprint row
other parts may still use, and the pin/pad check already reports an
acceptance whose hash no longer matches as stale. One query each per
workspace, not per part.
"""
from __future__ import annotations

from collections.abc import Collection
from uuid import UUID

from sqlalchemy import and_, func, select, tuple_
from sqlalchemy.orm import Session

from app.domain.eda.models import EdaDatafile, EdaFootprintModel, PinPadAcceptance

__all__ = ["stale_acceptances", "stale_placements"]


def stale_placements(
    db: Session, *, workspace_id: UUID, footprint_ids: Collection[UUID]
) -> dict[UUID, tuple[str, ...]]:
    """`{footprint_id: (model file name, …)}` for links that carry a
    stored placement."""
    if not footprint_ids:
        return {}
    rows = db.execute(
        select(EdaFootprintModel.footprint_id, EdaDatafile.name)
        .join(
            EdaDatafile,
            and_(
                EdaDatafile.id == EdaFootprintModel.datafile_id,
                EdaDatafile.workspace_id == EdaFootprintModel.workspace_id,
            ),
        )
        .where(EdaFootprintModel.workspace_id == workspace_id)
        .where(EdaFootprintModel.footprint_id.in_(sorted(footprint_ids)))
        .where(EdaFootprintModel.placement.is_not(None))
        .order_by(EdaFootprintModel.position.asc(), EdaDatafile.name.asc())
    ).all()
    out: dict[UUID, list[str]] = {}
    for footprint_id, name in rows:
        out.setdefault(footprint_id, []).append(name)
    return {key: tuple(names) for key, names in out.items()}


def stale_acceptances(
    db: Session, *, workspace_id: UUID, pairs: Collection[tuple[UUID, str]]
) -> dict[tuple[UUID, str], int]:
    """`{(part_id, footprint_sha256): count}` of acceptances recorded on
    that part against that footprint file."""
    if not pairs:
        return {}
    rows = db.execute(
        select(
            PinPadAcceptance.part_id,
            PinPadAcceptance.footprint_sha256,
            func.count(),
        )
        .where(PinPadAcceptance.workspace_id == workspace_id)
        .where(
            tuple_(PinPadAcceptance.part_id, PinPadAcceptance.footprint_sha256).in_(
                sorted(pairs, key=lambda pair: (str(pair[0]), pair[1]))
            )
        )
        .group_by(PinPadAcceptance.part_id, PinPadAcceptance.footprint_sha256)
    ).all()
    return {(part_id, sha): count for part_id, sha, count in rows}
