# Rulebook: adding a part

Audience: engineer (the workspace owner and AI agents acting for him)

The one place that says how a part enters the library so the KiCad library stays
clean: one symbol per passive class, one hosted footprint per standard package
and class, names that describe the part. It is a rulebook, not a tool manual: the
per-tool contract is in [MCP server](../api/mcp.md) and the REST pages under
[`api/`](../api/README.md). The MCP server instructions carry a short form of
this page (`backend/app/mcp/server.py`, `INSTRUCTIONS`).

Every rule below is enforced in code, and each cites where. Parts that went in
before these rules are cleaned up by the operator jobs in
[`runbooks/parametric-cad-rollout.md`](../runbooks/parametric-cad-rollout.md),
not by hand.

## The order

1. **Confirm the MPN.** `catalog_lookup(mpn=…)` (MCP) or the **Lookup** button
   on the create form. `match: fuzzy` means the distributor found a *different*
   part number: check it before going on.
2. **Pick the leaf category.** `list_categories`; create a missing leaf with
   `create_category` under the right parent, never file under a root.
3. **Validate.** `validate_part(…)` answers without writing.
4. **Create.** `create_part(mpn=…, category_id=…)` / `POST /api/parts`. Read
   `found_existing` and `created` before saying anything was added.
5. **Fill spec gaps** with `set_part_specs`, never in the name.
6. **CAD.** `get_part_eda` and read `symbol_source` / `footprint_source` before
   attaching anything. A parametric part needs nothing attached.
7. **Check.** `part_policy_status` until `complete`; `check_pin_pad` for a
   non-parametric part with its own symbol and footprint.

## Prerequisites: an MPN a distributor sells

A part created with an MPN is linked to every configured distributor (Mouser,
DigiKey) that sells that **exact** MPN, and gets its specs, prices and datasheet
from them in the same request. An MPN nobody sells is refused with 422
`part.not_available_from_providers` and nothing is written
(`backend/app/domain/parts/services/link_on_create.py:1-34`,
`backend/app/core/errors.py:289-291`). The owner keeps only parts he can buy.

- Fix the MPN (packaging suffix, typo, reel code) or pick a part that is sold.
  Do not drop the MPN to get the part in.
- A distributor that could not answer (`provider.quota_reserve_reached`,
  `provider.suspended`, `provider.pacing`, upstream down) gives a retryable 503;
  "could not ask" is never read as "does not exist". Wait and retry.
- A part **without** an MPN is created `local`. Only for mechanical items, test
  points, jumpers and in-house hardware.

## Category: always the leaf

The category decides whether a part is **parametric** (shares one symbol and
gets its footprint from its `package` spec) and what its name looks like.
File a 100 nF MLCC under **Capacitors → Ceramic**, not under **Capacitors**; a
Schottky under **Diodes → Schottky**. Polarised and non-polarised capacitors
live in different leaves because they use different symbols
(`backend/app/domain/categories/seed_tables.py:156-337`).

Parametric classes: chip/MELF resistors, ceramic and film capacitors,
electrolytic and tantalum capacitors, chip inductors, ferrite beads, rectifier /
Schottky / Zener / TVS diodes, single-colour LEDs, chip fuses, crystals, test
points, jumpers, mounting holes. Not parametric: ICs, transistors (pin order
differs per part), switches, special connectors, modules. The class list is
`backend/app/domain/categories/data/cad_canonical_entries.toml` (read by both
`scripts/cad_canonical_seed.py` and the `cad-wire` job).

In code, "parametric" is two separate tests, because a name and a CAD slot are
governed by different category settings:

| Test | True when | Governs | Code |
|---|---|---|---|
| Named by template | the category's nearest `value_template` reads a spec, not just `{mpn}` | the part's name | `backend/app/domain/parts/services/part_name_policy.py:62-89` |
| CAD-parametric | the category chain resolves a **hosted** default symbol, or carries a package map | the symbol and footprint slots, and the specs needed for `complete` | `backend/app/domain/eda/cad_enforcement.py:1-39` |

For every parametric class above both hold once `cad-wire` has run. Transistor
leaves (BJT, MOSFET) have a value template but no hosted symbol: they are named
by template and keep per-part CAD. A category with only a text
`default_symbol_ref` (`Device:R`) is not CAD-parametric: nothing hosted is
being protected.

## Specs

- Canonical keys come from the provider on create. Fill only what is missing,
  with `set_part_specs`; it never overwrites a provider value and reports those
  keys under `skipped_provider_owned`.
- A parametric part needs the keys its category's value template reads, plus
  `package` (e.g. resistors: `resistance`, `tolerance`, `package`;
  ceramic capacitors: `capacitance`, `voltage_rating`, `dielectric`,
  `package`). The category's `value_template` (`GET /api/categories`,
  **Settings → Categories**) names them. On a CAD-parametric part each missing
  key is an item `{field: "spec.<key>", rule_id: "builtin:parametric_spec",
  when: "complete"}` in `part_policy_status`, `create_part`'s `incomplete` and
  `validate_part`; it never blocks a create
  (`backend/app/domain/part_policy/parametric.py:51-77`).
- `package` is what picks the footprint. Store it as the provider gives it
  (`0402 (1005 Metric)`); it is normalised to `0402` when looked up
  (`backend/app/domain/eda/package_code.py:134-177`).
- Reserved keys (`image_url`, `datasheet_url`, `source_url`, `digikey:*`,
  `mouser:*`) are refused for the whole call.

## Naming

A part's name says what the component **is**, wherever it turns up: BOM, pick
list, KiCad chooser (`backend/app/domain/parts/naming.py:1-21`).

- **Category named by template** (passives, diodes, LEDs, crystals, fuses,
  and also transistor leaves): generated from the category's value template and
  the specs, behind the class letter: `R 10 kΩ 1% 0603`,
  `C 100 nF 50 V X7R 0402`. `create_part`, `POST /api/parts` and a
  `PATCH /api/parts/{id}` that changes the name ignore a passed `name` here: the
  part gets the rendered name, or its MPN until its specs can render the
  template, and the response says `name_generated: true`
  (`backend/app/domain/parts/services/part_name_policy.py:1-25`).
- **Everything else:** the MPN, optionally followed by a short generic
  function: `TPS61022RWUR boost converter`.
- **Never** a project role, net name, designator or project name. The role
  belongs on the project BOM line (designator, comment) or in the schematic.
  Outside a template-named category, a name the detector calls a `role` is
  refused with 422 `part.name_has_role`, carrying `role`, `rule`,
  `suggested_name` and a hint; MCP `create_part` returns it as `created: false`
  rather than a tool error, and `validate_part` lists it as a
  `builtin:name_has_role` item (`backend/app/core/errors.py:263-266`,
  `backend/app/domain/parts/name_roles.py:162-197`). A `review` verdict
  (`Header - main board`) is never refused. A PATCH checks only a changed name,
  so the legacy role-named parts stay editable; `part-rename --strip-role`
  renames them.

| Bad (seen in prod) | Good |
|---|---|
| `1M 1% - Return-node bias and servo sense` | `R 1 MΩ 1% 0402` |
| `100 nF 50V X7R - decoupling` | `C 100 nF 50 V X7R 0402` |
| `1k 1% 0402 - TL431 ref low-Z filter R` | `R 1 kΩ 1% 0402` |
| `TPS61022 for sensor board` | `TPS61022RWUR` or `TPS61022RWUR boost converter` |
| `U3 LDO` | `TLV75533PDBVR` or `TLV75533PDBVR LDO` |

## Symbol

- **Parametric:** never attach one. The part inherits its leaf's hosted default
  symbol (`C`, `R`, `C_Polarized`, `L`, `D_Schottky`, …); the schematic Value is
  rendered from the specs. `get_part_eda` reports `symbol_source: category`.
- **Not parametric:** search the hosted symbols first and reuse: one symbol per
  function (one dual op-amp symbol for every pin-compatible dual op-amp), not one
  per part. Upload only when nothing fits.
- On a CAD-parametric part, `import_vendor_zip`, `fetch_lcsc`,
  `upload_eda_asset(part_id=…)` and `POST /api/parts/{id}/eda/import` store the
  vendor symbol as a library entry (provenance) but do not attach it: MCP
  answers `symbol: "inherited"`, and both report the slot in `inherited`
  (`backend/app/domain/eda/cad_enforcement.py:1-39`).

## Footprint

- **Standard package in a parametric class:** never attach one. The `package`
  spec decides: the leaf (or nearest ancestor) maps the package code to a hosted
  canonical footprint, and `get_part_eda` reports `footprint_source:
  package_map` with `package_code` (`backend/app/domain/eda/cad_defaults.py:1-40`,
  [ADR-0037](../adr/0037-category-cad-defaults-resolution.md)). If it reports
  `none`, the fix is the part's `package` spec or the category's map, not a
  per-part footprint.
- **Each class keeps its own footprint and 3D body.** A capacitor `0402` and a
  resistor `0402` are different footprints (`C_0402_1005Metric`,
  `R_0402_1005Metric`) even with identical pads. Never map, share or merge one
  across classes.
- **Otherwise:** search the hosted footprints, upload once, and name it the
  KiCad way: `<Family>_<size>…`, e.g. `SOT-23-5`,
  `QFN-16-1EP_3x3mm_P0.5mm_EP1.7x1.7mm`. Not `0603 (2)`, not `0603-cap`.
- Uploading the same bytes under the same name returns the existing row
  (`created: false`, HTTP 200); a name held by different bytes is 409
  `eda.name_conflict` with `existing_id`
  (`backend/app/domain/eda/service.py:244-281`).
- A symbol or footprint whose geometry matches an existing entry is not
  created: pads (number, type, shape, size, position, drill, layers, chamfer;
  any pad order, but the same origin and orientation) and copper items, the
  same 3D model, and the same class when a category is given; for symbols,
  pins (with positions), the `Reference` prefix and the body drawing. A
  canonical upload never matches another canonical name, and a polarised
  two-pad footprint (diode/LED/electrolytic/tantalum) never matches at all. `POST /api/eda/symbols|footprints` answers 200 with the existing row
  and `found_existing: true`; MCP `upload_eda_asset` answers `created: false,
  found_existing: true` and attaches that entry
  (`backend/app/domain/eda/geometry_dedupe.py:330-353`). `import_vendor_zip`
  does not check yet; `footprint-dedupe` folds its twins afterwards.
- A per-part symbol or footprint on a CAD-parametric part, in a slot the
  category governs, needs `override_reason`: `PUT /api/parts/{id}/eda` /
  `set_part_eda` without one is 422 `eda.override_reason_required` with
  `slots` and `inherited` (sending back the value the slot already holds is
  fine). Every override that lands writes a `part_eda.cad_override` audit row
  with the reason (`backend/app/core/errors.py:379-382`).

## 3D model

Canonical footprints carry KiCad's own 3D model reference; nothing to do. For a
footprint you uploaded, upload the STEP (`upload_eda_asset(kind="model3d")`) and
link it to the footprint, not to the part. The placement is fitted on link; check
it in the CAD tab preview.

## SPICE

- A part may hold several models, each with its origin and conditions — e.g. one
  Murata file per DC bias. `attach_spice_model(part_id_or_mpn, datafile_id,
  origin, dc_v, temp_c, note)` adds one; `origin` is `vendor`, `murata_mirror`,
  `converted` or `user` (`backend/app/mcp/tools/spice_models.py:41-97`).
  `detach_spice_model` removes one.
- The default model (`spice_datafile_id`) is the one KiCad simulates; set it with
  `set_part_eda` or `upload_eda_asset(kind="spice", part_id=…)`.
- Bind the pins with `set_spice_binding` **after** any `set_part_eda`, which
  resets `sim_pins`.
- Record what you know with `set_asset_metadata` (origin, model kind,
  validity). Review is the owner's, in the app.

## Datasheet

The provider supplies the datasheet URL on create and the hourly
`datasheet-backfill` job stores the PDF. For a document the provider lacks
(application note, PCN, a better datasheet), `request_part_document(url=…)`
queues an https PDF; the hourly job fetches it. `list_part_documents` shows what
is stored and what is pending.

## What the tools do for you

- `create_part` with an MPN links the distributors and fills specs, prices and
  datasheet; an MPN already in the workspace returns that part with
  `found_existing: true` and writes nothing.
- A part with no symbol or footprint of its own inherits them from its category
  tree: hosted default symbol, then the package map, then the text defaults.
- `import_vendor_zip` and `upload_eda_asset(part_id=…)` fill only a part's
  **empty** slots, and on a CAD-parametric part leave the governed ones empty.
- A passed name in a template-named category is replaced by the generated one.
- Identical bytes are stored once (content-addressed).

## Refusals and what to do

| Code | Where | Do |
|---|---|---|
| `part.not_available_from_providers` (422) | `create_part`, `POST /api/parts` | Fix the MPN or pick a buyable part. |
| `provider.quota_reserve_reached` / `provider.suspended` / `provider.pacing` (503) | create, `catalog_lookup` | Stop for today / wait minutes / wait `retry_after_ms`. Not "no match". |
| `found_existing: true` (success) | `create_part` | Report that the part already existed. REST answers 409 `part.mpn_conflict` with `existing_id`. |
| `part.policy_violation` | `create_part`, `POST /api/parts` | Fill each `missing[]` field per its `hint`, retry. |
| `part.name_or_mpn_required` | create | Pass an MPN (or, for a local part, a name). |
| `part.name_has_role` (422) | create, name-changing update, `validate_part` (as a `missing` item) | Use `suggested_name` (the MPN plus any generic function); put the role on the BOM line. |
| `name_generated: true` (success) | create, update | The name you passed was replaced; report the generated one. |
| `custom_field.reserved_key` | `set_part_specs` | Leave provider-owned keys alone. |
| `eda.name_conflict` (409) | uploads | Reuse `existing_id`, or rename. Never upload a `(2)` twin. |
| `found_existing: true` on upload | `upload_eda_asset`, `POST /api/eda/symbols|footprints` | An entry with the same geometry exists; use the returned one. |
| `eda.override_reason_required` (422) | `set_part_eda`, `PUT /api/parts/{id}/eda` | Leave the slot empty to inherit; pass `override_reason` only for a real per-part exception. |
| `symbol: "inherited"` / `inherited: [...]` (success) | importers, `upload_eda_asset(part_id=…)` | The category supplies that slot; the vendor file is stored, not attached. |
| `eda.archived` (409) | category map, `set_part_eda` | Pick an active entry. |
| `eda.lcsc_disabled` | `fetch_lcsc` | Use a vendor zip; LCSC is off unless the owner enables it. |
| `auth.token_read_only` | any write tool | Ask for a full-access token. |

## How the owner edits a canonical footprint

The footprint every `0402` capacitor uses is one hosted row; change it once and
every part that inherits it follows.

1. Download it: `footprint_file_url` on `GET /api/parts/{id}/eda` of any part
   using it (`/api/eda/files/{ws_id}/{sha256}.kicad_mod?name=…`). Edit it in
   KiCad's footprint editor.
2. **Settings → Categories → CAD** on the category that maps the package: note
   the footprint row.
3. Upload the edited file. Same name: archive the old row first (archiving frees
   the name; uploading different bytes under a held name is 409
   `eda.name_conflict`). New name: upload it as is.
4. Re-point the package to the new row: **Map package** on the same category
   (`PUT /api/categories/{id}/package-footprints/{package}`). Every part in that
   category and below with that package now gets the new footprint; an archived
   mapped footprint stops resolving, so do step 3 and 4 together.
5. Fitted 3D placements and pin/pad acceptances tied to the old footprint go
   stale; re-check one part in the CAD tab.

There is no in-place "new version" route for a hosted footprint
(`backend/app/api/routes/eda.py`), so archive + upload + re-point is the
procedure. The same steps apply to a category's default symbol, with
**Save symbol** in place of **Map package**.
