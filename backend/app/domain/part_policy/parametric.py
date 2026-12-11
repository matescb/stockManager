"""Built-in completeness for parts in a parametric category.

A part in a parametric category (`domain/eda/cad_enforcement.py`: the
category tree supplies a hosted default symbol, or maps packages to
footprints) has no symbol or footprint of its own. What it shows on the
schematic is the category's Value template rendered from its specs, and
its footprint is the one its `package` spec maps to. So a capacitor with
no `capacitance` draws a bare `C`, and one with no `package` has no
footprint at all — the part is not complete, whatever the workspace
policy says.

Hence two built-in requirements, reported by every caller of the policy
evaluator (`part_policy_status`, `validate_part`, the `incomplete` list
on create) with `rule_id: "builtin:parametric_spec"` and
`when: "complete"`:

* every spec key the category's (inherited) Value template reads —
  `{mpn}` excepted, it is a part column;
* `package`.

They never block a create: a spec is written after the part exists
(`set_part_specs`, or the provider import an `mpn` create runs).

Workspace isolation: the category and spec lookups all filter by the
workspace id passed in.
"""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.domain.categories.models import PartCategory
from app.domain.eda import cad_enforcement, kicad_specs
from app.domain.eda.value_template import MPN_PLACEHOLDER, PLACEHOLDER_PATTERN

__all__ = [
    "BUILTIN_PARAMETRIC_SPEC",
    "missing_for_payload",
    "missing_for_part",
    "required_spec_keys",
]

BUILTIN_PARAMETRIC_SPEC = "builtin:parametric_spec"
_PACKAGE_KEY = cad_enforcement.PACKAGE_KEY


def required_spec_keys(
    db: Session, *, ws_id: UUID, category_id: UUID | None
) -> tuple[list[str], str | None]:
    """The spec keys a part filed under `category_id` must carry, in
    template order with `package` last, and the template they come from.
    `([], None)` for a non-parametric (or absent / archived) category."""
    if category_id is None:
        return [], None
    supply = cad_enforcement.category_supply(
        db, ws_id=ws_id, category_id=category_id, package=None
    )
    if not supply.parametric:
        return [], None
    category = db.execute(
        select(PartCategory)
        .where(PartCategory.id == category_id)
        .where(PartCategory.workspace_id == ws_id)
    ).scalar_one()
    template = kicad_specs.rules_by_category(
        db, workspace_id=ws_id, categories=[category]
    )[category.id].value_template
    keys = [
        key
        for key in dict.fromkeys(PLACEHOLDER_PATTERN.findall(template or ""))
        if key not in (MPN_PLACEHOLDER, _PACKAGE_KEY)
    ]
    return [*keys, _PACKAGE_KEY], template


def _item(key: str, template: str | None) -> dict[str, Any]:
    if key == _PACKAGE_KEY:
        why = (
            "it picks the part's footprint from the category's package map "
            '(e.g. "0402", "SOD-123")'
        )
    else:
        why = f"the category's Value template {template!r} renders it on the schematic"
    return {
        "field": f"spec.{key}",
        "key": key,
        "rule_id": BUILTIN_PARAMETRIC_SPEC,
        "when": "complete",
        "message": f"Spec `{key}` is required for a part in a parametric category",
        "hint": (
            f"Set the `{key}` spec — MCP `set_part_specs` with "
            f'{{"{key}": …}}, or POST /api/custom-fields with key `{key}`; {why}.'
        ),
    }


def _missing(
    keys: list[str], template: str | None, specs: Mapping[str, str]
) -> list[dict[str, Any]]:
    return [_item(key, template) for key in keys if not (specs.get(key) or "").strip()]


def missing_for_payload(
    db: Session, *, ws_id: UUID, category_id: UUID | None
) -> list[dict[str, Any]]:
    """Before the part exists it has no specs, so every required key is
    outstanding."""
    keys, template = required_spec_keys(db, ws_id=ws_id, category_id=category_id)
    return _missing(keys, template, {})


def missing_for_part(db: Session, *, ws_id: UUID, part: Any) -> list[dict[str, Any]]:
    keys, template = required_spec_keys(db, ws_id=ws_id, category_id=part.category_id)
    if not keys:
        return []
    specs = kicad_specs.custom_fields_by_part(
        db, workspace_id=ws_id, part_ids=[part.id], keys=set(keys)
    ).get(part.id, {})
    return _missing(keys, template, specs)
