"""Loaded-media keys — which roll a template prints on, which roll is loaded.

The cab SQUIX holds ONE roll at a time (shared with skladVA), and the owner
switches between a 25x25 mm sticker roll and a 10x5 mm, six-across PCB label
roll. A job rendered for one roll and shipped while the other is loaded wastes
labels at best and, with the wrong ``S`` geometry, makes the printer stop on a
synchronisation error (status ``E``) at worst.

So every template has a *media key* — ``"{width}x{height}x{columns}"`` in mm,
e.g. ``"10x5x6"`` — and so does every print job rendered from one
(``print_jobs.media``). The workspace records the roll currently loaded
(``workspaces.loaded_label_media``, same key shape). The print service ships a
job only when the two agree; otherwise the job stays ``queued`` with the
reason ``"waiting for media 10x5x6"`` and goes out on the first dispatch pass
after the owner switches the setting.

Either side being unknown means "no opinion", which is today's behaviour: no
setting -> every job prints; a job with no media (written before the column
existed) -> printed regardless.

Pure module: no DB, no settings.
"""

from __future__ import annotations

from typing import Any

# Column width of ``print_jobs.media`` / ``workspaces.loaded_label_media``.
MEDIA_KEY_MAX_LENGTH = 40

_WAITING_PREFIX = "waiting for media "


def _mm(value: Any) -> str:
    """Millimetres rounded to 0.01 and printed without trailing zeros."""
    return f"{round(float(value), 2):g}"


def media_key(width_mm: Any, height_mm: Any, columns: Any) -> str:
    """Canonical key for a roll: ``"10x5x6"``, ``"25x25x1"``, ``"50x30x1"``."""
    return f"{_mm(width_mm)}x{_mm(height_mm)}x{int(columns or 1)}"


def template_media_key(template: Any) -> str:
    """The media key of a template (or any object with the same attributes)."""
    return media_key(
        getattr(template, "width_mm", 0),
        getattr(template, "height_mm", 0),
        getattr(template, "columns", 1) or 1,
    )


def parse_media_key(key: str) -> tuple[float, float, int]:
    """Inverse of :func:`media_key`. Raises ``ValueError`` on a malformed key."""
    width, height, columns = key.split("x")
    return float(width), float(height), int(columns)


def waiting_reason(job_media: str) -> str:
    """The visible reason a held job carries in ``print_jobs.error``."""
    return f"{_WAITING_PREFIX}{job_media}"


def is_waiting_reason(error: str | None) -> bool:
    return bool(error) and str(error).startswith(_WAITING_PREFIX)


def held_reason(loaded: str | None, job_media: str | None) -> str | None:
    """Why a job must not print now, or None when it may.

    ``loaded`` is the workspace setting, ``job_media`` the job's key. Unknown
    on either side never holds (see the module docstring).
    """
    if not loaded or not job_media or loaded == job_media:
        return None
    return waiting_reason(job_media)


__all__ = [
    "MEDIA_KEY_MAX_LENGTH",
    "held_reason",
    "is_waiting_reason",
    "media_key",
    "parse_media_key",
    "template_media_key",
    "waiting_reason",
]
