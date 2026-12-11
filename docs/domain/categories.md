# Categories

Audience: engineer

`part_categories` — the workspace-scoped bucket a part belongs to, the tree
it hangs in, and the KiCad metadata it carries. The REST surface is
[`api/categories.md`](../api/categories.md); this page is the model and the
rules, plus the `category-seed` job that fills a workspace's tree in.

## The row

| Column | What |
|---|---|
| `name`, `description`, `sort_order` | Display. `name` is unique per workspace among active rows. |
| `parent_id` | Adjacency-list parent, NULL for a root. `ON DELETE SET NULL` (alembic 0078). |
| `library_slug` | The `SM_{slug}.kicad_sym` filename stem. Unique per workspace, **not** sibling-scoped. |
| `refdes_prefix` | Schematic reference designator — `R`, `C`, `Q`. |
| `default_symbol_ref` / `default_footprint_ref` | KiCad `LibNick:Entry` strings used when the part names neither. |
| `default_symbol_id` | A HOSTED symbol as the category default; outranks `default_symbol_ref` on the same row. `ON DELETE SET NULL` + workspace trigger (alembic 0092). |
| `footprint_filters` | Footprint-chooser globs. |
| `value_template` | Renders the schematic `Value` from the part's canonical specs. NULL inherits. |
| `kicad_fields` | Canonical spec keys emitted as hidden symbol fields. NULL inherits; `[]` means "emit none". |
| `list_columns` | Canonical spec keys the parts list shows as columns when filtered to this category, in order. Max 12. NULL inherits; `[]` means "no spec columns". Alembic 0083. |
| `list_sort` | `{"key": …, "dir": "asc"\|"desc"}` — that listing's default sort. NULL inherits. Alembic 0083. |

The last four columns all **inherit up `parent_id`, independently of each
other**, and all four read an explicit `[]` / a set value as a child
overriding its ancestors. `list_columns` and `list_sort` are the only two
that have nothing to do with KiCad: they exist because `DataTable`'s
hidden-column map is per-browser `localStorage`, and "resistors show
resistance, tolerance and power" is a fact about resistors that the whole
workspace should see. Their key vocabulary is validated against the
category's effective spec schema by
`backend/app/domain/parts/services/spec_columns.py`, which is also where the
schema's tree walk, the batched value fetch and the JOINed sort live.

Source: `backend/app/domain/categories/models.py`. The module's own rules —
uniqueness, slug stability, why the tree walks live in Python — are in
`backend/app/domain/categories/README.md`.

## Resolution order, and why the seed matters

`kicad_library.py::_resolve_symbol` resolves a part's symbol in this
order:

1. `part_eda.symbol_ref_external` — a string the user typed.
2. `part_eda.symbol_id` — a symbol this workspace hosts.
3. the nearest category (the part's own, then its ancestors) that names a
   symbol: its hosted `default_symbol_id`, else its `default_symbol_ref`.
4. nothing; the part gets no symbol.

The footprint follows the same shape, with the category's **package map**
(`category_package_footprints`, alembic 0093: `package code → hosted
footprint`, per category) between the part and the text default — the part's
`package` spec picks the footprint. Full rules, and why nearest-wins rather
than hosted-wins: [ADR-0037](../adr/0037-category-cad-defaults-resolution.md);
the resolver is `backend/app/domain/eda/cad_defaults.py`. The hosted
canonical entries are copied from the official KiCad libraries by
`scripts/cad_canonical_seed.py` on the owner's PC (see
[categories API § CAD defaults](../api/categories.md#cad-defaults)); the
operator job `cad-wire` then points each wired category at them on the
server.

Step 3 is the one the category owns, and it was NULL on every category in
production. Every vendor zip a workspace imports ships its own symbol and
lands at step 2, so eighty imported resistors meant eighty `R` symbols in
the KiCad chooser, all drawing the same two-terminal box. Pointing the
passive categories at KiCad's own `Device` library collapses that to one
symbol per class — and ships no symbol bytes at all, because a
`Device:R` is resolved by the KiCad install, not by us.

## `category-seed`

An operator-run [backend job](../deployment.md#operator-run-jobs) that gives
a workspace the tree those defaults hang off — 28 rows, twelve of them
roots. Each carries `refdes_prefix`, footprint filters, `kicad_fields`, and
(where the class has a generic symbol) a `Device:*` `default_symbol_ref` and
a `value_template`.

The passive roots have children, because the sub-class changes the spec set:

| Root | Refdes | Children |
|---|---|---|
| Resistors | `R` | — |
| Capacitors | `C` | Ceramic / Electrolytic / Tantalum / Film |
| Inductors | `L` | Power / Ferrite bead / Common-mode choke |
| Diodes | `D` | Rectifier / Schottky / Zener / TVS / LED |
| Transistors | `Q` | BJT NPN / BJT PNP / MOSFET N / MOSFET P |

The active-component roots have none. A bare "Connectors" is still a
connector, so the root itself carries the slug and the fields:

| Root | Refdes | Symbol | Why that symbol |
|---|---|---|---|
| ICs | `U` | — | There is no `Device:U`; an IC's symbol is drawn per part. |
| Connectors | `J` | — | Depends on the pin count. |
| Crystals & Oscillators | `Y` | `Device:Crystal` | KiCad uses `Y` for crystals and `X` for oscillators. One category covers both, because no vendor taxonomy separates them reliably and the spec keys overlap; it takes the commoner prefix and an oscillator part overrides it on itself. |
| Fuses | `F` | `Device:Fuse` | Generic member of its family, like `Device:D`. |
| Switches | `SW` | — | A SPDT and a DIP-8 are not the same drawing. |
| Transformers | `T` | — | Winding count is part of the symbol. |
| Mechanical | `H` | — | Nothing to draw. Its `kicad_fields` is an explicit `[]`, so `package` is never emitted on a mounting hole. |

A default symbol that is wrong for every part in a class is worse than no
default: with none, the chooser falls through to the part's own symbol
instead of offering a two-pin box.

```bash
# dry run — prints a CSV of what it would do, writes nothing
docker compose -f docker-compose.dev.yml exec backend \
    python -m app.cli.run_job category-seed
# then, after reading it
docker compose -f docker-compose.dev.yml exec backend \
    python -m app.cli.run_job category-seed --apply
```

What it will and won't do:

- **Creates** a category only when the workspace has no active one with that
  name under that parent, matched case-insensitively. Roots match by name
  anywhere in the workspace, so a *Capacitors* the user filed under their own
  *Passives* umbrella keeps its place and the leaves hang off it.
- **Fills** `description`, `refdes_prefix`, `default_symbol_ref`,
  `footprint_filters`, `value_template` and `kicad_fields` on a category that
  already exists, but only where the column is still NULL (or blank, or an
  empty array). `kicad_fields = []` counts as set — it is how a category says
  "emit no symbol fields" against a parent that emits some.
- **Never** renames, re-parents, re-orders, overwrites or deletes anything.
- **Reports and skips** rather than working around a collision: a name or a
  `library_slug` already used elsewhere in the workspace, an archived
  category of that name, a parent that was itself skipped, or a nesting that
  would pass `tree.MAX_DEPTH`.
- **Refuses to guess between two categories with the same name.**
  `uq_part_categories_ws_name` is case-*sensitive*, so `Resistors` and
  `resistors` are two legal rows. The seed matches case-insensitively, sees
  two answers, and skips with "two active categories share this name" — a
  rename for a human, not a coin toss that a re-run could decide the other
  way.

It takes the workspace-tree advisory lock (`tree.py::lock_workspace_tree`)
before reading, but that lock does not cover every writer: `create_category`
only takes it when the new category has a parent, so a concurrent create of a
*root* can take a name between the check and the flush. That is a lost race,
not a bug — the workspace is rolled back to a savepoint, reported as
`skipped` with `another writer took a name or slug mid-run`, and the run
carries on with the next workspace. Re-run the job; it is idempotent.

The report is CSV on stdout (`workspace_id, workspace_name, path, action,
category_id, detail`); the logging goes to stderr, so
`… category-seed > seed.csv` gives a clean file. `category_id` is blank for a
row a dry run would create — the id exists only so children can be planned
against it, and printing a UUID that will never exist would be a lie in the
operator's report.

`--apply` writes one `audit_log` row per changed workspace, action
`category.seed`. `target_ids` names every category the run wrote, created
**and** updated: an update writes KiCad metadata onto a category a user made,
which is exactly what the audit trail is for. The comment is action counts
only, because a category name is user data.

A `--workspace` that names no workspace is an error, not an empty report.
Exit 0 with a header-only CSV reads as "there was nothing to do", which is
the one answer a typo in a UUID must not produce.

`--report <path>` sends the CSV to a file instead of stdout, on a dry run
as well as an apply. A path that cannot be opened is the same kind of
usage error as an unknown `--workspace`: exit 2 with a readable message.

Source: `backend/app/domain/categories/seed.py`, data in
`seed_tables.py`, pinned by `backend/tests/test_category_seed.py`.

### The templates are checked against the spec schema

A `value_template` placeholder that is not a canonical spec key for that
category renders empty on every part, forever, and nothing fails — you find
out with a schematic open. So `test_category_seed.py::
test_template_and_field_keys_are_canonical_for_the_category` resolves each
seeded path through `spec_schema.category_slug_for` (the same function the
import path uses) and refuses a key the resulting schema does not define.
Adding a row to `seed_tables.py` with a made-up key fails the build.

See [ADR-0034](../adr/0034-spec-schema.md) for the spec schema itself.

### Apply the spec normalisation first

A `value_template` renders whatever placeholders resolve and drops the rest,
and `kicad_library.py` prefers a non-empty render over `parts.name`. So a
resistor that carries a `package` spec but no canonical `resistance` renders
a Value of `0603` — technically correct, useless on a schematic, and worse
than the provider description it replaced.

That is not a seed bug, it is an ordering one. Run the `spec-normalize`
backfill first, so the passives have canonical specs, and only then
`category-seed --apply`. Parts with no specs at all are unaffected: an empty
render falls back to the part name, which is the behaviour that was there
before.

## `category-refine`

Provider import files a part one level up when the leaf it wanted does not
exist (`resolve_category_path_or_root`), so a workspace that ran the seed
afterwards still holds its capacitors under a bare *Capacitors*, which has no
symbol and no package map. `category-refine` (operator-run, dry run by
default, `--apply` requires `--report`) moves each part filed DIRECTLY under
a seed root into the leaf its stored description and canonical specs name.
The rules are `domain/categories/refine_rules.py`: the modifier words of
`spec_schema_tables.REFINEMENT_RULES` (mapped to leaves through
`spec_category_map.CATEGORY_PATH_FOR_SLUG`), plus distributor shorthand
(`CER`, `ALUM`, `TANT`, X7R-style dielectric codes), spec keys that name a
leaf on their own (`vz`, `ripple_current`, `color`), and the leaves no schema
slug covers (Ferrite bead, Common-mode choke, MOSFET N/P, BJT NPN/PNP). A
part moves only when every piece of evidence names the same leaf; a part
below the root is never a candidate. The report ends with the gap list:
parametric-class parts with no `package` spec. Columns and flags:
[deployment § Operator-run jobs](../deployment.md#operator-run-jobs).

## `symbol-collapse`

The companion job, for workspaces that already imported vendor zips. It
clears `part_eda.symbol_id` on exactly the parts where the symbol came from
a vendor zip (`eda_symbols.source != 'manual'`) **and** the part's category
has a `default_symbol_ref` to fall back on, so the category default finally
applies. Dry run by default, same as above.

```bash
docker compose -f docker-compose.dev.yml exec backend \
    python -m app.cli.run_job symbol-collapse
```

It leaves alone: hand-uploaded symbols (except under the plain passive rule
below), external refs the user typed, parts
whose category has no default, archived symbols (already falling through to
the default), and footprints — a footprint is per-package and genuinely
per-part.

"No default" means an empty string as well as NULL. `kicad_library.py:298`
reads the column for truthiness, so a category patched to `""` resolves to no
symbol at all; clearing `symbol_id` against it would leave those parts with
no symbol, and `_document` drops a part with no symbol out of the library
entirely. The predicate is `coalesce(default_symbol_ref, '') != ''` for that
reason and must stay that way. (`category-seed` repairs the underlying state:
a blank string counts as unset, so the seed fills it.)

It also re-checks each `part_eda` row against the symbol the report was built
from, and skips anything that changed in between — a `PUT /parts/{id}/eda`
between the dry run and the apply is a user decision. The audit row, the
comment count and the job's return value are all built from what was actually
cleared, so none of them can over-claim.

The report adds `symbol_id`, `rule`, `action` (`would_clear` / `cleared` /
`skipped` / `kept`) and `detail` to the columns, so a skipped race is visible
rather than silently missing, and `symbol_id` is what you re-attach to undo a
clear. Because nothing else remembers that id, `--apply` requires `--report`
(`backend/app/cli/run_job.py`, `requires_report=True`).

The `eda_symbols` rows themselves survive, unless you pass `--archive-orphans`
(below). Another part may still reference one, and they are the record of what
was imported.

### Plain passive symbols (parametric CAD phase 3)

The rule above is `vendor_symbol`. A second rule applies when the part's
category resolves, nearest category first, to a **hosted** default symbol
(`default_symbol_id`, ADR-0037). The job can read that symbol's pins, so it
compares them with the part's own symbol. It clears the part's own symbol,
`manual` or vendor (never a `canonical` one), when either test passes:

| Rule | Test |
|---|---|
| `identical_pins` | Same pins as the default: numbers, names and electrical types. Any symbol name. |
| `plain_passive` | Exactly 2 pins, the name matches `^(C\|R\|L\|D\|LED\|FB)_`, and the default also has 2 pins with the same numbers and names. Electrical types are not compared. |

A pin named `~`, `""` or its own number counts as unnamed. Polarised and
non-polarised symbols are never mixed. A symbol is polarised when a pin is
named `+`, `-`, `A` or `K`, or its name contains `Polar`, `Pol`, `Elec`,
`Tant` or starts with `CP_`. Both symbols must agree on that before either
rule counts. The name check is needed because KiCad's `C_Polarized` names both
pins `~`, the same as `C`. A diode whose pin 1 is `A` does not collapse onto a
`D` whose pin 1 is `K`.

A part in a hosted-default category that the rules refuse is listed as `kept`
with the reason in `detail`. That list is the owner's review. A category with
only a text default (`Device:R`) keeps the `vendor_symbol` rule alone: its pins
cannot be read, so hand-uploaded symbols stay.

### `--archive-orphans`

```bash
python -m app.cli.run_job symbol-collapse --archive-orphans --report /tmp/collapse.csv
```

It also archives hosted symbols that nothing references any more. Symbols are
archived, never deleted. An orphan is an active, non-`canonical` symbol that
no `part_eda.symbol_id` and no category's `default_symbol_id` in its workspace
points at. References from archived parts and archived categories count, so
restoring one never finds its symbol gone. The list is built after the clears,
so it includes the symbols this run frees. A dry run computes the same list
from the parts it would clear.

Orphans appear in the report with `rule=orphan` and `action` set to
`would_archive` or `archived`. `--apply` writes one `eda_symbol.archived` audit
row per workspace with the symbol ids. To undo, restore each id with
`POST /api/eda/symbols/{id}/restore`. The file is content-addressed and stays
on disk.

Source: `backend/app/domain/eda/symbol_collapse.py`,
`symbol_collapse_rules.py` and `symbol_collapse_orphans.py`, pinned by
`backend/tests/test_symbol_collapse.py` and
`backend/tests/test_symbol_collapse_passive.py`.

## `footprint-collapse`

The package-map companion (parametric CAD plan, Phase 3 item 9). A part's own
footprint — a vendor `.kicad_mod` the importer attached, or a
`Resistor_SMD:…` ref somebody typed — hides the category package map, because
`_resolve_footprint` reads the map only when the part names nothing. This job
clears `part_eda.footprint_id` / `footprint_ref_external` so the map answers.
Dry run by default; `--apply` requires `--report`, because the CSV is the only
record of which footprint or typed ref each part had.

```bash
docker compose -f docker-compose.dev.yml exec backend \
    python -m app.cli.run_job footprint-collapse --report /tmp/fc.csv
```

A part is a candidate only when its `package` spec resolves through a package
map on its category or an ancestor, exactly as the KiCad library would resolve
it (`cad_defaults.footprint`). The pads of the old and the mapped footprint
are compared (`domain/eda/pad_geometry.py`): pads pair by number, and the
report carries both pad counts, the worst pad-size delta and the worst
pad-position delta in mm. The part is **flagged and not changed** when:

- the pad count or the pad numbers differ;
- either delta exceeds `--tolerance-mm` (default 0.15);
- the geometry cannot be read — an unreadable file, or an external stock ref,
  whose file lives in the user's own KiCad. External refs are compared by
  entry name only (`Capacitor_SMD:C_0402_1005Metric` against a mapped
  `C_0402_1005Metric`). `--trust-stock-names` clears a matching name; a
  differing one (a resistor footprint on a capacitor) stays flagged.

Each row also lists what goes stale on the old footprint: the model files whose
link carries a fitted 3D placement (`stale_model_placements`) and the number of
pin/pad acceptances the part has against the old footprint's file hash. Neither
is changed — the placement belongs to a footprint row other parts may use, and
the pin/pad check already reports a hash-mismatched acceptance as stale.

It leaves alone parts with no `package` spec or no map entry, archived parts,
parts whose own footprint is archived (the map already answers), the footprint
rows themselves, and any config changed between the read and the write
(`skipped`). `action` is `would_clear` / `cleared` / `flagged` / `skipped`.
`--apply` writes one `eda.footprint_collapse` audit row per changed workspace.

Source: `backend/app/domain/eda/footprint_collapse.py`, pinned by
`backend/tests/test_footprint_collapse.py` and
`backend/tests/test_pad_geometry.py`.

## See also

- [`api/categories.md`](../api/categories.md) — the REST surface
- [`eda.md`](eda.md) — the KiCad library tables and the naming contract
- [ADR-0034](../adr/0034-spec-schema.md) — canonical specs, value templates,
  per-category spec columns
- [`api/parts.md`](../api/parts.md#per-category-spec-columns) — the
  `spec_columns` / `sort=spec:<key>` query surface
- `backend/app/domain/categories/README.md` — the module's own hard rules
