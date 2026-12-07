# ADR-0037: A part's symbol and footprint inherit from its category tree, per class

Audience: engineer

- **Status**: Accepted
- **Date**: 2026-12-07
- **Supersedes**: —
- **Superseded by**: —

## Context

The KiCad HTTP library gave a part its own symbol/footprint (external ref,
then hosted entry) and, failing that, its OWN category's text refs
(`default_symbol_ref`, `default_footprint_ref`). Nothing inherited down the
tree, and a category could only name a symbol in the user's local KiCad
libraries, never one stockManager hosts. So every resistor and capacitor in
prod carried a per-part symbol (~75 near-identical `R_*` / `C_*`) and a
per-part footprint (the same land pattern under many names).

The parametric CAD plan wants one hosted symbol per passive class and one
hosted footprint per standard package, edited once and followed by every
part. Two owner rules constrain it: each class keeps its own footprint and
3D body even where the pads are identical (a capacitor `0402` is not a
resistor `0402`), and a polarised part must never be drawn with a
non-polarised symbol.

## Decision

Two new category inputs (alembic 0092, 0093) and one resolution order,
implemented once in `backend/app/domain/eda/cad_defaults.py:137-187` and
called from `backend/app/domain/eda/kicad_library.py:317-358`:

- **Symbol**: part external ref → part hosted symbol → walk the part's
  category and its ancestors, nearest first; the first category that names
  a symbol wins, and on that category the hosted `default_symbol_id`
  outranks the `default_symbol_ref` text → none.
- **Footprint**: part external ref → part hosted footprint → the part's
  `package` spec, normalised to package-code candidates
  (`backend/app/domain/eda/package_code.py:128-179`), looked up in
  `category_package_footprints` on the nearest category that maps any
  candidate → the nearest `default_footprint_ref` → none.

The package map is keyed per category, never workspace-wide, so the owner's
per-class rule is structural rather than a convention. Archived rows never
resolve: an archived ancestor ends the walk, an archived hosted default or
mapped footprint is skipped. Every answer carries its source (`part_external`,
`part`, `category`, `package_map`, `category_text`, `none`), reported on the
part's EDA record over REST and MCP
(`backend/app/domain/eda/cad_defaults.py:367-390`).

## Consequences

- **Good**: one canonical `C` symbol and one `C_0402_1005Metric` serve every
  ceramic capacitor; editing either changes them all. The pin/pad check, the
  part policy and MCP's missing-CAD list (`find_parts_missing_eda`,
  `get_part`, `export_parts`) read the same resolution
  (`part_references`), so "has a symbol" means what KiCad is served and an
  agent is never told to attach a copy of what a part already inherits. The category side costs at most three
  queries per page, none per part.
- **Behaviour change**: text refs now inherit. A part in a subcategory that
  names nothing used to get no symbol from the parent's
  `default_symbol_ref`; it now does. Prod's tree is flat today, so nothing
  moves until categories are nested. `footprint_filters` still apply from the
  part's own category only.
- **Nearest-wins, not hosted-wins**: a leaf's `Device:C_Polarized` text beats
  a hosted `C` on its root. A hosted default anywhere above outranking a text
  default below would draw electrolytics with a non-polarised symbol.
- **The package map outranks a text default at any distance**: it is chosen
  from the part's own package; the text default is a guess for the category.
- **What it forbids**: a second copy of the order. Anything that reports or
  checks a part's symbol/footprint goes through
  `kicad_library.part_references`. A shared, workspace-wide package table.
- **Tooling**: the canonical entries are copied from the official KiCad
  libraries by `scripts/cad_canonical_seed.py`, run on the owner's PC (the
  libraries are local), uploaded with `source=canonical`. It is not an
  operator-run server job and gets no sidecar.

## References

- Plan: parametric CAD, phase 1.
- Migrations: `backend/alembic/versions/0092_category_default_symbol.py`,
  `backend/alembic/versions/0093_category_package_footprints.py`.
- Tests: `backend/tests/test_cad_category_resolution.py`,
  `backend/tests/test_category_cad_api.py`,
  `backend/tests/test_package_code.py`,
  `backend/tests/test_cad_canonical_seed.py`.
- Related: [ADR-0028](0028-hard-delete-policy-and-workspace-trigger-contract.md)
  (trigger contract), [ADR-0034](0034-spec-schema.md) (the canonical
  `package` spec key).
