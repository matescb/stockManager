"""A part's name never carries a project role — enforced where names are written.

Phase 4b of the parametric CAD plan; the detector is
`domain/parts/name_roles.py`, shared with the `part-rename --strip-role`
job so the two cannot disagree about what a role is.

Two rules, applied by REST `POST /api/parts`, `PATCH /api/parts/{id}`,
MCP `create_part`, and reported by both `validate_part` doors:

* **Parametric category** (its nearest `value_template` names a spec,
  not just `{mpn}`): a supplied name is ignored. The part is named by the
  rendered template (`R 10 kΩ 1% 0603`) or, until its specs can render
  it, by its MPN. The response says `name_generated: true`.
* **Everywhere else**: a name that is not the MPN and that the detector
  calls a `role` is refused with 422 `part.name_has_role`, carrying the
  role text, a `suggested_name` (the MPN plus whatever generic function
  the name had) and a hint pointing at the BOM line. A `review` verdict
  is NOT refused: the detector is conservative and a refusal the user
  cannot argue with must be certain.

**Only a CHANGED name is checked on update.** The 53 prod parts named by
role keep working for every unrelated edit; the job renames them.

Nothing here writes an audit row or commits; the callers own both.
"""
from __future__ import annotations

from typing import Any
from uuid import UUID

from fastapi import status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.errors import ErrorCodes, raise_http
from app.domain.categories.models import PartCategory
from app.domain.eda.kicad_specs import rules_by_category
from app.domain.eda.value_template import MPN_PLACEHOLDER, PLACEHOLDER_PATTERN
from app.domain.parts.models import Part
from app.domain.parts.name_roles import RoleFinding, detect_role, generic_mpn_name
from app.domain.parts.naming import canonical_name

__all__ = [
    "NAME_ROLE_HINT",
    "NAME_ROLE_RULE_ID",
    "apply_generated_name",
    "is_parametric_category",
    "name_role_items",
    "patched_name_is_generated",
    "refuse_role_name",
    "rename_is_parametric",
    "role_finding",
]

NAME_ROLE_RULE_ID = "builtin:name_has_role"
NAME_ROLE_HINT = (
    "A library part is reused across projects, so its name describes the "
    "part, never its job on one board. Name it by its MPN (optionally plus "
    "a short generic function, e.g. 'TPS61022RWUR boost converter') and "
    "put the role on the project BOM line: designator, comment or notes."
)


def is_parametric_category(
    db: Session, *, workspace_id: UUID, category_id: UUID | None
) -> bool:
    """Whether parts in this category are named by its value template.

    The template is inherited from the nearest ancestor, the same walk
    the KiCad library and `naming.canonical_names` do. `{mpn}` alone is
    the default for non-passives and names nothing parametric. The
    category lookup carries the workspace filter, so a foreign id reads
    as "not parametric" rather than borrowing another tenant's template.
    """
    if category_id is None:
        return False
    category = db.execute(
        select(PartCategory)
        .where(PartCategory.workspace_id == workspace_id)
        .where(PartCategory.id == category_id)
        .where(PartCategory.archived_at.is_(None))
    ).scalar_one_or_none()
    if category is None:
        return False
    rule = rules_by_category(db, workspace_id=workspace_id, categories=[category]).get(
        category.id
    )
    template = rule.value_template if rule is not None else None
    if not template:
        return False
    return bool(set(PLACEHOLDER_PATTERN.findall(template)) - {MPN_PLACEHOLDER})


def role_finding(name: str | None, mpn: str | None) -> RoleFinding | None:
    """The detector's `role` finding for a name that is not the MPN, else None."""
    text = (name or "").strip()
    if not text or text == (mpn or "").strip():
        return None
    finding = detect_role(text, mpn)
    return finding if finding.is_role else None


def refuse_role_name(name: str | None, mpn: str | None) -> None:
    """422 `part.name_has_role` when `name` carries a project role."""
    finding = role_finding(name, mpn)
    if finding is None:
        return
    raise_http(
        status.HTTP_422_UNPROCESSABLE_ENTITY,
        ErrorCodes.PART_NAME_HAS_ROLE,
        f"the name carries a project role ({finding.role!r}); "
        "a part name describes the part, not its job on a board",
        role=finding.role,
        rule=finding.rule,
        suggested_name=generic_mpn_name(finding, mpn),
        hint=NAME_ROLE_HINT,
    )


def apply_generated_name(db: Session, *, workspace_id: UUID, part: Part) -> bool:
    """Name `part` by its category's template (or MPN); True when it did.

    False — and the name left alone — outside a parametric category, or
    when there is nothing to generate from (no renderable specs and no
    MPN). The caller has already role-checked the name for that case.
    """
    if not is_parametric_category(
        db, workspace_id=workspace_id, category_id=part.category_id
    ):
        return False
    db.flush()
    generated = (
        canonical_name(db, workspace_id=workspace_id, part=part)
        or (part.mpn or "").strip()
    )
    if not generated:
        return False
    part.name = generated
    return True


def rename_is_parametric(
    db: Session, *, workspace_id: UUID, part: Part, data: dict[str, Any]
) -> bool:
    """PATCH, before `data` is applied: is this a rename the template owns?

    Only a CHANGED name is checked, so a part named before the rule (prod
    has 53 named by role) stays patchable for everything else. A rename
    outside a parametric category is role-checked here and may raise 422.
    """
    if "name" not in data or data["name"] == part.name:
        return False
    if is_parametric_category(
        db,
        workspace_id=workspace_id,
        category_id=data.get("category_id", part.category_id),
    ):
        return True
    refuse_role_name(data["name"], data.get("mpn", part.mpn))
    return False


def patched_name_is_generated(db: Session, workspace_id: UUID, part: Part) -> bool:
    """PATCH, after `data` is applied to a parametric rename: generate the name.

    False when there is no MPN and the specs are too thin to render; the
    supplied name then stays, so it gets the role check after all.
    """
    if apply_generated_name(db, workspace_id=workspace_id, part=part):
        return True
    refuse_role_name(part.name, part.mpn)
    return False


def name_role_items(
    db: Session, *, workspace_id: UUID, name: str | None, mpn: str | None,
    category_id: UUID | None,
) -> tuple[list[dict[str, Any]], bool]:
    """What `validate_part` reports about the name: `(missing items, generated)`.

    The same decision the create makes: a parametric category with an
    MPN generates the name (no refusal possible); otherwise a role name
    is one `when: "create"` item, which makes `ok` false.
    """
    mpn_clean = (mpn or "").strip()
    if mpn_clean and is_parametric_category(
        db, workspace_id=workspace_id, category_id=category_id
    ):
        return [], True
    finding = role_finding(name, mpn)
    if finding is None:
        return [], False
    return [
        {
            "field": "name",
            "rule_id": NAME_ROLE_RULE_ID,
            "when": "create",
            "code": ErrorCodes.PART_NAME_HAS_ROLE,
            "message": f"the name carries a project role ({finding.role!r})",
            "hint": NAME_ROLE_HINT,
            "role": finding.role,
            "suggested_name": generic_mpn_name(finding, mpn),
        }
    ], False
