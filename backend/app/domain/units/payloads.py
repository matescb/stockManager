"""Payload rules for the bench events: ``fw_flashed`` and ``test_result``.

Called from ``service._validate_payload``, so the same rules hold for every
door an event comes through — the UI's ``/api/units/{id}/events``, a
station's ``/api/units/by-code/{code}/events`` and the MCP
``record_unit_event`` tool (ADR-0038).

``fw_flashed``: ``fw_version`` (required), ``fw_image_sha256`` (64 hex),
``tool`` (what flashed it, e.g. ``nrfjprog 10.24``) and ``result``
(``ok`` | ``fail``, default ``ok``). A failed flash is recorded but does not
change the unit's cached firmware — see ``service.apply_event``.

``test_result``: ``result`` (``pass`` | ``fail``), ``name`` (which test),
optional ``summary`` and optional ``attachment_id`` — an attachment already
uploaded on THIS unit, in this workspace (the station uploads it through
``POST /api/units/by-code/{code}/attachments`` first).
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.domain.attachments.models import Attachment

FLASH_RESULTS: tuple[str, ...] = ("ok", "fail")
TEST_RESULTS: tuple[str, ...] = ("pass", "fail")
TOOL_MAX = 100
NAME_MAX = 200
SUMMARY_MAX = 2000


class PayloadError(ValueError):
    """A payload that breaks the rules; the service turns it into a 422."""


class AttachmentMissing(LookupError):
    """``attachment_id`` names no attachment on this unit; becomes a 404."""


def _optional_text(payload: dict[str, Any], key: str, limit: int) -> str | None:
    value = payload.get(key)
    if value is None:
        return None
    if not isinstance(value, str) or len(value) > limit:
        raise PayloadError(f"payload.{key} must be text of at most {limit} characters")
    return value.strip() or None


def _is_sha256(value: Any) -> bool:
    return (
        isinstance(value, str)
        and len(value) == 64
        and all(c in "0123456789abcdefABCDEF" for c in value)
    )


def check_fw_flashed(payload: dict[str, Any]) -> dict[str, Any]:
    out = dict(payload)
    version = payload.get("fw_version")
    if not isinstance(version, str) or not version.strip():
        raise PayloadError("payload.fw_version is required")
    sha = payload.get("fw_image_sha256")
    if sha is not None and not _is_sha256(sha):
        raise PayloadError("payload.fw_image_sha256 must be 64 hex characters")
    out["fw_image_sha256"] = sha.lower() if sha else None
    out["tool"] = _optional_text(payload, "tool", TOOL_MAX)
    result = payload.get("result", "ok")
    if result not in FLASH_RESULTS:
        raise PayloadError("payload.result must be ok or fail")
    out["result"] = result
    return out


def check_test_result(
    db: Session, *, workspace_id: UUID, unit_id: UUID, payload: dict[str, Any]
) -> dict[str, Any]:
    out = dict(payload)
    if payload.get("result") not in TEST_RESULTS:
        raise PayloadError("payload.result must be pass or fail")
    name = _optional_text(payload, "name", NAME_MAX)
    if name is None:
        raise PayloadError("payload.name is required")
    out["name"] = name
    out["summary"] = _optional_text(payload, "summary", SUMMARY_MAX)
    raw = payload.get("attachment_id")
    if raw is None:
        out["attachment_id"] = None
        return out
    try:
        attachment_id = UUID(str(raw))
    except ValueError as exc:
        raise PayloadError("payload.attachment_id must be a UUID") from exc
    found = db.execute(
        select(Attachment.id).where(
            Attachment.id == attachment_id,
            Attachment.workspace_id == workspace_id,
            Attachment.object_type == "unit",
            Attachment.object_id == unit_id,
        )
    ).first()
    if found is None:
        raise AttachmentMissing("attachment not found on this unit")
    out["attachment_id"] = str(attachment_id)
    return out
