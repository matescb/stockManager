# EDA API

Audience: engineer

`/api/eda` — the workspace's KiCad library (symbols, footprints, 3D models, SPICE models), the per-part configuration that names entries from it, and the importers that fill it from a vendor zip or LCSC.

## Conventions

See [API conventions](./README.md) for envelope, errors, pagination.

Two routers, mounted four times (`backend/app/main.py:588-613`), all four with `dependencies=_member_gate`:

| Router | Prefix |
|---|---|
| `eda.router` | `/api/eda` |
| `eda.parts_router` | `/api/parts` |
| `eda_import.router` | `/api/eda` |
| `eda_import.parts_router` | `/api/parts` |

`_member_gate` (`backend/app/main.py:547`) lets `GET` / `HEAD` / `OPTIONS` through for any role and answers `403` `resource.insufficient_role` to a viewer on anything else (`backend/app/core/deps.py:514-532`). So every read below is open to viewers; every write needs member+.

Rate limits bucket per workspace (`key_func=workspace_key`), and are live only in prod ([ADR-0012](../adr/0012-uvicorn-single-worker-slowapi.md)): uploads `20/minute` (`backend/app/api/routes/eda.py:68`), configuration `60/minute` (`eda.py:69`), imports `10/minute` (`backend/app/api/routes/eda_import.py:61`), LCSC `5/minute` (`eda_import.py:63`), 2D previews `120/minute` (`eda.py:740`).

Three routes on this surface do **not** return the envelope: `GET /api/eda/files/{ws_id}/{filename}` streams a `FileResponse`, and the two [2D preview](#2d-previews) routes return a raw KiCad document. The KiCad-facing surfaces live outside `/api` entirely — see [kicad](kicad.md).

Cross-workspace and unknown ids are `404`, never `403` (`backend/app/domain/eda/service.py:218-236`). Codes: `eda_symbol.not_found`, `eda_footprint.not_found`, `eda_datafile.not_found`, `part.not_found` (`backend/app/core/errors.py:273-275`, `:225`).

## The library

Symbols, footprints and data files are three tables with one shape, so their routes are near-identical. What differs: only symbols and footprints carry a `category_id`; only data files carry a `kind`. See [domain/eda](../domain/eda.md) for the model.

### `GET /api/eda/symbols`

List the workspace's symbols, ordered by name.

**Request** — query parameters

| Field | Type | Required | Notes |
|---|---|---|---|
| `include_archived` | bool | no | Default `false`. |
| `limit` | int | no | Default `200`, max `1000`. |

**Response** — `200 OK`

```json
{ "data": [{ "id": "…", "name": "R_10k", "sha256": "…", "size_bytes": 812,
             "source": "manual", "category_id": "…", "archived_at": null }],
  "status": { … } }
```

`source` is server-controlled and is one of `manual`, `snapeda`, `samacsys`, `ultralibrarian`, `easyeda` (`backend/app/domain/eda/models.py:25`).

**Notes**

- Source: `backend/app/api/routes/eda.py:78-87`
- Service: `backend/app/domain/eda/service.py:200-215`

### `GET /api/eda/footprints`, `GET /api/eda/datafiles`

Same parameters. Footprints return the same body as symbols; data files return `kind` (`step` | `wrl` | `spice`) instead of `category_id`, and are ordered by `(kind, name)`.

**Notes**

- Source: `backend/app/api/routes/eda.py:231-241`, `eda.py:458-468`

### `POST /api/eda/symbols`

Upload one `.kicad_sym` holding exactly one symbol.

**Request** — `multipart/form-data`

| Field | Type | Required | Notes |
|---|---|---|---|
| `file` | file | yes | A `.kicad_sym` document, or a bare `(symbol …)` node. |
| `name` | string | no | Max 200. Defaults to the name parsed out of the file. |
| `category_id` | uuid | no | Must be an active category in this workspace. |
| `source` | string | no | `manual` (default) or `canonical` — the label `scripts/cad_canonical_seed.py` puts on copies of official KiCad entries ([ADR-0037](../adr/0037-category-cad-defaults-resolution.md)). Any other value is a 422; vendor sources come from the importer only. Not applied on the 200 dedupe path. |

**Response** — `201 Created`, or **`200 OK`** when the upload deduped onto an existing row (`eda.py:146`). A symbol whose signature (pin numbers, names, electrical types, units and positions, the `Reference` prefix, and the body drawing without stroke/font styling) equals an active entry's — and, when `category_id` is sent, whose class matches that entry's — also answers **`200 OK`** with the existing row and `found_existing: true`; nothing is created. A `source=canonical` upload matches only a `canonical` entry of the same name (`domain/eda/geometry_dedupe.py::find_twin`). The store is content-addressed, so re-uploading identical bytes under the same name returns the existing row untouched — no audit row, and **a `category_id` sent on that path is not applied**; re-filing an entry is a `PATCH` (`service.py:252-263`).

**Errors**

| Status | Code | Condition |
|---|---|---|
| 413 | `eda.file_too_large` | Input over the per-kind cap. Carries `max_bytes`. |
| 422 | `eda.empty_file` | Zero bytes. |
| 422 | `eda.invalid_file` | Not UTF-8, contains NULs, unparseable, or the wrong root token. |
| 422 | `eda.multiple_symbols` | More than one symbol in the file. Carries `symbol_count` and `symbol_names` (first 20, each ≤80 chars). Import it as a library instead. |
| 422 | `eda.file_too_large` | The **re-emitted canonical form** busts the cap (`backend/app/domain/eda/storage.py:161-181`). |
| 409 | `eda.name_conflict` | An active row holds this name with different bytes. Carries `existing_id`, `existing_name` — except on the lost-race path, which carries neither (`service.py:159-171`). |
| 404 | `category.not_found` | Unknown or foreign `category_id`. |
| 409 | `category.archived` | The named category is archived and the value is changing. Carries `existing_id`. |

Caps live in `MAX_BYTES_BY_KIND` (`storage.py:88-92`): symbol 1 MiB, footprint 2 MiB, SPICE 1 MiB; STEP and WRL fall through to `settings().MAX_UPLOAD_BYTES` (10 MiB).

**Notes**

- Source: `backend/app/api/routes/eda.py:90-147`
- Validation: `backend/app/domain/eda/storage.py:184-222`
- Audit: `eda_symbol.uploaded`, comment `sha256=<sha>` (plus ` source=canonical` for a canonical upload) — only on the 201 path.

### `POST /api/eda/footprints`

Same shape, `source` included. Accepts `.kicad_mod`; the pre-6.0 `(module …)` spelling parses too (`storage.py:237`). Audit `eda_footprint.uploaded`. The duplicate check compares the pad signature (pad number, type, shape, size, position, drill, layers, chamfer and trapezoid delta at 0.01 mm, plus non-pad copper and zones; pad order is normalised, the footprint's own origin and orientation are not) AND the 3D model reference (hosted models by content, KiCad/vendor paths by file stem) AND, when `category_id` is sent, the class. A capacitor footprint and a resistor footprint with the same pads never match, and a polarised two-pad footprint (a diode/LED/electrolytic/tantalum category, or a name like `D_…`, `LED_…`, `CP_…`) never matches anything: which pad its silkscreen marks is not compared. A match answers `200 OK` with the existing row and `found_existing: true`.

### `POST /api/eda/datafiles`

Same shape minus `category_id`. `kind` is derived from the filename extension, never from the bytes — the three formats share no reliable discriminator (`eda.py:484-486`):

| Extension | `kind` | Stored as |
|---|---|---|
| `.step`, `.stp` | `step` | `.step` |
| `.wrl`, `.vrml` | `wrl` | `.wrl` |
| `.lib`, `.sub`, `.cir`, `.mod`, `.spice` | `spice` | `.lib` |

Anything else is `422` `eda.unsupported_kind`. STEP must start `ISO-10303-21` and WRL `#VRML` (`storage.py:97-98`); SPICE is only checked for valid UTF-8, because the simulator is the arbiter of what is in it. Audit `eda_datafile.uploaded`, comment `kind=<kind>,sha256=<sha>`.

### `PATCH /api/eda/{symbols,footprints,datafiles}/{id}`

Rename, and for symbols and footprints re-file into a category.

**Request**

| Field | Type | Required | Notes |
|---|---|---|---|
| `name` | string | no | Min 1, max 200. Explicitly `null` is `422` `eda.field_not_nullable`. |
| `category_id` | uuid \| null | no | Symbols and footprints only; `null` clears it. |

`extra="forbid"` — an unknown key is a `422`.

**Notes**

- Renaming a symbol or footprint **rewrites the stored file**, because the name lives inside the s-expression. The rewrite lands at a new content hash, so `sha256` and `size_bytes` move with it and the old blob stays on disk unreferenced ([ADR-0005](../adr/0005-content-addressed-assets.md), `service.py:353-378`). Data files carry no embedded name and are not rewritten.
- Renaming an **archived** entry skips the collision check — an archived entry holds no name, and the conflict surfaces at restore instead (`service.py:331-341`).
- Source: `backend/app/api/routes/eda.py:150-174`
- Audit: `eda_symbol.updated` / `eda_footprint.updated` / `eda_datafile.updated`, comment `fields=<sorted set>`.

### `POST /api/eda/{symbols,footprints,datafiles}/{id}/archive` and `/restore`

Soft-archive and un-archive. Both answer `200` with `data: null`.

The unique indexes are partial on `archived_at IS NULL`, so **archiving frees the name**. Archiving an already-archived row is a no-op; restoring re-checks the name and answers `409` `eda.name_conflict` if someone took it meanwhile (`service.py:392-417`).

**Notes**

- Source: `backend/app/api/routes/eda.py:176-223`, `eda.py:323-368`, `eda.py:562-607`
- Audit: `<entity>.archived` / `<entity>.restored`.

## 3D models on a footprint

### `GET /api/eda/footprints/{footprint_id}/models`

The footprint's 3D links, ordered by `position`. Returns `[{ "datafile_id": "…", "position": 0 }]`.

### `POST /api/eda/footprints/{footprint_id}/models`

Attach a 3D model. An **upsert**, not a create: re-linking an existing pair updates its `position` rather than conflicting (`service.py:445-449`).

**Request**

| Field | Type | Required | Notes |
|---|---|---|---|
| `datafile_id` | uuid | yes | Must be a `step` or `wrl` data file. |
| `position` | int | no | Default `0`, range 0–1,000,000. KiCad renders the first model. |

**Response** — `200 OK` with the footprint's **full** model list, not just the new link.

**Errors** — `422` `eda.unsupported_kind` when the data file is a SPICE model; `404` for an unknown footprint or data file.

### `DELETE /api/eda/footprints/{footprint_id}/models/{datafile_id}`

Detach. Unlinking a pair that was never linked answers `200` — `DELETE` is idempotent and the caller's intent holds either way (`service.py:493-497`). The footprint id must still exist.

**Notes**

- Both write audit `eda_footprint.updated` against the **footprint**, comment `model_linked=<id>` / `model_unlinked=<id>`.
- Linking touches the footprint's `updated_at` explicitly (`service.py:49-65`). That timestamp is what the [PCM package](kicad.md#the-pcm-repository) derives its version from, so without it a 3D change would never reach an installed copy.

## Per-part configuration

### `GET /api/parts/{part_id}/eda`

The part's EDA configuration, or `data: null` if it has none. Works on archived parts (`eda.py:915-918`).

**Response** — `200 OK`

```json
{ "data": { "part_id": "…", "symbol_id": "…", "symbol_ref_external": null,
            "footprint_id": "…", "footprint_ref_external": null,
            "spice_datafile_id": null, "value": "10k", "keywords": null,
            "footprint_filters": ["R_*"], "exclude_from_bom": false,
            "exclude_from_board": false, "exclude_from_sim": true,
            "sim_device": null, "sim_pins": null, "sim_params": null,
            "spice_binding": { "source": "none", "state": "no_model",
                               "validated": false } },
  "status": { … } }
```

`spice_binding` (SM-009, additive) is the structured SPICE binding — the same
object MCP `get_part_eda` reports, built by
`domain/eda/spice_binding_read.py::binding_payload`. It is always present on a
configured part, with a `state`: `bound` / `native_primitive` / `none` (a
stored binding, with `validated`, `issues`, `ports`, `pin_map`, …),
`free_text` (hand-written `sim_pins`, unchecked), `unbound` (a SPICE file
attached and nothing bound; carries `spice_datafile_id` and `spice_name`) or
`no_model`. A part with no configuration still answers `data: null`. The
field is read-only: `PUT` neither takes nor needs it, and bindings are written
by the MCP tool `set_spice_binding` ([mcp.md](./mcp.md#spice-pin-binding)).

`courtyard_mm` and `footprint_file_url` (edaflow SM-019, additive) answer "how
big is this part on the board" without KiCad. For a hosted footprint
(`footprint_id`), `courtyard_mm` is `{w, h, source}` in mm: the bounding box of
the `F.CrtYd` graphics, or of the pads when the footprint draws no courtyard
(`source`: `courtyard` | `pads`), measured from the stored `.kicad_mod` by
`domain/eda/model_fit.py::footprint_size` — the same points the 3D-model fit
uses. `footprint_file_url` is the `GET /api/eda/files/...` link to that file.
Both are null for an external or missing footprint, or an unreadable file.
Pinned by `backend/tests/test_part_eda_courtyard.py`.

`symbol_source`, `symbol_ref_resolved`, `footprint_source`,
`footprint_ref_resolved` and `package_code` (parametric CAD phase 1, additive)
say where each KiCad slot resolves from and the ref the HTTP library emits for
it — `part_external`, `part`, `category` (the category tree's hosted default
symbol), `package_map` (the category's footprint for the part's `package`
spec; `package_code` is the code that matched), `category_text` or `none`
([ADR-0037](../adr/0037-category-cad-defaults-resolution.md),
[categories.md](./categories.md#cad-defaults)). `courtyard_mm` /
`footprint_file_url` follow the resolved hosted footprint, so a package-mapped
part reports the mapped file. A part with no configuration still answers
`data: null`; MCP `get_part_eda` reports the sources for it too. Pinned by
`backend/tests/test_cad_category_resolution.py`.

`spice_models` (SM-020 part 2, additive) lists every SPICE model of the part:
the default (`spice_datafile_id`) first, then the attached ones by bias and
temperature, each `{datafile_id, name, sha256, origin, conditions: {dc_v,
temp_c}, note, is_default, archived, file_url}`. `origin` is `vendor`,
`murata_mirror`, `converted`, `user` or null. Pinned by
`backend/tests/test_part_spice_models.py`.

### `PUT /api/parts/{part_id}/spice-models/{datafile_id}`

Attach a SPICE data file of this workspace to the part, or re-describe one
already attached; this includes the default model, which is how it gets an
origin. Body `{origin?, dc_v?, temp_c?, note?}`, a full replacement of the
description. The default model is never changed here. Attaching to a part with
no EDA configuration creates an empty one. Responds with the part's whole
`spice_models`. Refusals: `422 eda.unsupported_kind` (not a SPICE file),
`422 eda.spice_model_invalid`, `409 eda.archived`, `404` for another
workspace's file. Migration 0091 (`part_spice_models`).

### `DELETE /api/parts/{part_id}/spice-models/{datafile_id}`

Detach. For the default model this drops only its description; it stays the
default. `404 eda.spice_model_not_attached` when not attached.

### `PUT /api/parts/{part_id}/eda`

Replace the configuration, creating it if absent.

**A full replacement, not a merge.** Every field is optional and one the caller omits is written as its default — `null`, or `false`/`true` for the exclusion flags (`service.py:639-644`). That is what `PUT` means, it is what the CAD tab sends (the whole form on every save), and it is the only reading under which "clear the symbol" is expressible. A client that `PATCH`es by `PUT` — sending only `{"value": "10k"}` — wipes the symbol, footprint and filters.

**Request**

| Field | Type | Notes |
|---|---|---|
| `symbol_id` | uuid \| null | A symbol this workspace hosts. |
| `symbol_ref_external` | string \| null | Max 200. A `LibNick:Entry` into the user's own libraries. |
| `footprint_id` | uuid \| null | |
| `footprint_ref_external` | string \| null | Max 200. |
| `spice_datafile_id` | uuid \| null | Must be a `spice` data file. |
| `value` | string \| null | Max 120. |
| `keywords` | string \| null | Max 300. |
| `footprint_filters` | string[] \| null | Max 50 items, each 1–100 chars. |
| `exclude_from_bom` | bool | Default `false`. |
| `exclude_from_board` | bool | Default `false`. |
| `exclude_from_sim` | bool | Default **`true`** — no config means no simulation model, and KiCad errors on a symbol that claims simulability it lacks. |
| `sim_device` | string \| null | Max 60. |
| `sim_pins` | string \| null | Max 300. |
| `sim_params` | string \| null | Max 500. |
| `override_reason` | string \| null | Max 500. Required for a new per-part symbol / footprint on a parametric part — see below. Not stored on the row; audited. |

Each slot is named **either** by a hosted id or by an external ref, never both. Both null means "inherit the category default".

**Parametric parts.** When the part's category tree supplies a hosted default symbol, or a package map that matches the part's `package` spec, that slot is the category's ([Parametric-category enforcement](#parametric-category-enforcement)). A payload that puts something **new** into such a slot — hosted or external — is refused with `eda.override_reason_required` unless it carries `override_reason`. Sending back the value the slot already holds is not a new override, so the CAD tab's whole-form save keeps working on a part that already has one. Leaving the slot empty is how a part inherits. On this 422 the CAD tab (`web/src/routes/parts/detail/PartCad.tsx`) names the governed slots and shows an **Override reason** field; the next save sends it.

**Errors**

| Status | Code | Condition |
|---|---|---|
| 422 | `eda.ref_conflict` | Both halves of one slot set. Carries `slot` (`"symbol"` or `"footprint"`). |
| 409 | `eda.archived` | The referenced entry is archived. Carries `existing_id`. |
| 422 | `eda.unsupported_kind` | `spice_datafile_id` names a non-SPICE data file. |
| 422 | `eda.override_reason_required` | A new symbol / footprint on a slot the parametric category supplies, without `override_reason`. Carries `slots` (e.g. `["symbol"]`) and `inherited` (`{slot: {source, ref}}` — what the part inherits instead). |
| 404 | `part.not_found` | Unknown, foreign **or archived** part. |

**Notes**

- Source: `backend/app/api/routes/eda.py` (`put_part_eda`), gate in `backend/app/api/routes/_eda_shared.py::check_cad_override`.
- Audit: `part_eda.updated`, target `part_eda`, target id the **part's** id, comment `fields=<sorted set>`. An override also writes `part_eda.cad_override` against the part, comment `slots=<sorted>;reason=<override_reason>`.
- The response is the same shape as `GET`, `spice_binding` included.

### `DELETE /api/parts/{part_id}/eda`

Drop the configuration. A hard delete, not an archive (`service.py:647-654`). Deleting a configuration that does not exist is a `200`, not a `404`.

### `GET /api/parts/{part_id}/eda/assets`

`{assets, can_review}` — `assets` is the same per-slot map `get_part_eda`
returns over MCP ([mcp.md § Asset metadata and review](./mcp.md#asset-metadata-and-review)):
origin, SPICE `model_kind`, simulators, `valid_for` / `not_valid_for`, note
and `review: {state, by, by_name, at, against}` for the **current sha256**
of each hosted file. `can_review` is true only for an `owner` / `admin`
browser session. Archived parts included.

- Source: `backend/app/api/routes/eda_asset_review.py`
- Service: `backend/app/domain/eda/asset_metadata.py`

### `PUT /api/parts/{part_id}/eda/{kind}/review`

`kind` is `symbol` | `footprint` | `model3d` | `spice`. Body (`extra="forbid"`):
`{state: "unreviewed"|"reviewed"|"rejected", against?: str≤500, sha256?: str}`.
Records the reviewer and time on the file's current version; `unreviewed`
clears reviewer, time and `against`. Returns `{kind, asset}`. Audit:
`eda_asset_review.set` (`kind=…,sha256=…,state=…`).

**Who.** A workspace `owner` or `admin` signed in with a **session cookie**.
Every API token — including the owner's own full-access token — and every
member or viewer session is refused. Descriptive metadata has no REST writer;
it is the MCP `set_asset_metadata` tool.

| Status | Code | When |
|---|---|---|
| 403 | `eda.review_requires_owner` | API token, or a member session |
| 403 | `resource.insufficient_role` | viewer (the router's member gate fires first) |
| 404 | `part.not_found` | unknown or other-workspace part |
| 409 | `eda.asset_not_attached` | the slot is empty or names a local KiCad library |
| 409 | `eda.asset_changed` | `sha256` was sent and the file has been replaced since |
| 422 | `eda.asset_metadata_invalid` | `against` too long |

Rate limit `60/minute` per workspace.

## Pin/pad check and accepted findings

The symbol-pin / footprint-pad comparison that MCP exposes as
`check_pin_pad` ([MCP § Pin/pad check](mcp.md#pinpad-check)), on the CAD tab,
plus a per-part record of findings a person has looked at and accepted
(SM-008b, migration 0090, table `pin_pad_acceptances`).

### `GET /api/parts/{part_id}/eda/pin-pad`

The `check_pin_pad` object (verdict, `findings.classified`, counts,
`stale_acceptances`, hashes) plus `can_accept` — whether THIS caller may
accept findings (owner/admin session). Readable by any member and by API
tokens. Archived parts are readable.

### `POST /api/parts/{part_id}/eda/pin-pad/accept`

```json
{"finding_kind": "pad_without_pin", "number": "33", "note": "EP, grounded by the copper pour"}
```

Accepts one finding of the check as computed **now** on the part's current
files. The acceptance stores both files' sha256s: replace the symbol or the
footprint and it no longer applies — it moves to `stale_acceptances` and the
finding counts again. Accepting the same finding on the same files again
updates the note, who and when. Responds with the recomputed check.

| Status | Code | Condition |
|---|---|---|
| 403 | `eda.review_requires_owner` | Not an owner/admin browser session. **Every API token is refused**, the owner's own full-access token included. |
| 404 | `eda.pin_pad_finding_not_found` | The current files have no such finding. Carries `finding_kind`, `number`. |
| 409 | `eda.pin_pad_not_checkable` | The part is `not-checkable` (carries `reason`); there is nothing to accept. |
| 422 | `eda.pin_pad_note_required` | The finding is `electrical` and `note` is empty. |
| 404 | `part.not_found` | Unknown, foreign or archived part. |

Audit: `eda_pin_pad.accepted`, target `part_eda`, target id the part's id,
comment `kind=…,class=…,symbol_sha256=…,footprint_sha256=…` (never the note).

### `DELETE /api/parts/{part_id}/eda/pin-pad/accept?finding_kind=…&number=…`

Revokes every acceptance of that finding on the part, stale ones included —
or, with `&symbol_sha256=…&footprint_sha256=…`, only the one made on those
files (how the CAD tab clears a single stale row; one hash without the other is
`422 eda.pin_pad_hash_pair`). Same 403 as above;
`404 eda.pin_pad_acceptance_not_found` when there is none.
Audit: `eda_pin_pad.revoked`, comment `kind=…,removed=<n>`.

Source: `backend/app/api/routes/eda_pin_pad.py`,
`backend/app/domain/eda/pin_pad_acceptance.py`.

## Importers

Three entry points, one plan. `vendor_zip.py` and `lcsc.py` decide what an archive or an LCSC part offers, touching no database and no filesystem; `importer.py` is the only thing that writes it down. See [domain/eda § import pipeline](../domain/eda.md#the-import-pipeline).

There is no dry-run endpoint — every import parses, writes, then responds.

### `POST /api/parts/{part_id}/eda/import`

Import a vendor archive and wire what it found to this part.

**Request** — `multipart/form-data`

| Field | Type | Required | Notes |
|---|---|---|---|
| `file` | file | yes | A vendor zip. Capped at `MAX_UPLOAD_BYTES` (10 MiB). |
| `overwrite` | bool | no | Default `false`. |
| `category_id` | uuid | no | Filed onto the symbols and footprints created. |
| `override_reason` | string | no | Max 500. Attach the vendor symbol / footprint even where the part's parametric category supplies it. Audited. |

`overwrite=false` fills **empty slots only** — an import is additive by default, and a slot naming an external `LibNick:Entry` counts as occupied (`backend/app/domain/eda/importer.py:469-478`). `value`, `keywords` and the exclusion flags are never touched by an import.

**Response** — `200 OK`

```json
{ "data": { "vendor": "samacsys", "symbol": { "id": "…", "name": "…", "created": true },
            "footprint": { … }, "datafiles": [ … ], "part_eda_updated": true,
            "skipped": [{ "filename": "readme.txt", "reason": "unsupported file type" }],
            "inherited": ["symbol"], "overridden": [],
            "symbol_source": "category", "symbol_ref_resolved": "PCM_SM_canonical:C",
            "footprint_source": "part", "footprint_ref_resolved": "PCM_SM_uncategorized:…" },
  "status": { … } }
```

`inherited` lists the slots whose vendor file was stored but **not** attached because the part's parametric category supplies them; `overridden` the slots attached anyway under `override_reason`. `*_source` / `*_ref_resolved` say where KiCad resolves each slot from after the import — the same vocabulary as [`GET /api/parts/{part_id}/eda`](#get-apipartspart_ideda).

At most one symbol and one footprint — the plan is narrowed to this part before anything is written. `created: false` means the row already held these exact bytes. `part_eda_updated` is `false` when nothing was written: either nothing was importable, or every target slot was occupied and `overwrite` was false.

**Vendor detection** (`backend/app/domain/eda/vendor_zip.py:224-231`) is by directory name and is **case-sensitive** — the capital `CAD` is the whole discriminator:

| Layout | `vendor` |
|---|---|
| a `KiCad/` directory (3D in a sibling `3D/`) | `samacsys` |
| a `KiCAD/` directory | `ultralibrarian` |
| flat root | `snapeda` |

The vendor only decides the `source` column; nothing about extraction branches on it, and an archive matching none of the shapes is still imported.

### `POST /api/eda/import`

Import an archive or a bare multi-symbol `.kicad_sym` into the library, wired to no part.

**Request** — `multipart/form-data`: `file` (required), `category_id` (optional). No `overwrite`. The format is sniffed from the leading bytes (`PK` → zip), not the extension (`eda_import.py:281-290`).

**Response** — `200 OK`

```json
{ "data": { "vendor": "manual", "created": 12, "reused": 3,
            "symbols": [ … ], "footprints": [ … ], "datafiles": [ … ], "skipped": [ … ] },
  "status": { … } }
```

A bare `.kicad_sym` reports `vendor: "manual"`.

### `POST /api/parts/{part_id}/eda/fetch-lcsc`

Fetch CAD data for an LCSC part number from EasyEDA and import it.

**Request** — JSON

| Field | Type | Required | Notes |
|---|---|---|---|
| `lcsc_id` | string | yes | Pattern `^C\d{1,10}$`, max length 11. |
| `overwrite` | bool | no | Default `false`. Same semantics as the zip import. |
| `override_reason` | string \| null | no | Max 500. Same semantics as the zip import. |

**Response** — `200 OK`, the same body as the part-bound zip import, with `vendor: "easyeda"`.

**Errors**

| Status | Code | Condition |
|---|---|---|
| 404 | `eda.lcsc_not_found` | EasyEDA has no CAD data for the id. **A network failure looks the same** — the upstream client swallows it into the same empty response, so the message names both possibilities (`backend/app/domain/eda/lcsc.py:110-116`). |
| 502 | `eda.lcsc_unavailable` | EasyEDA unreachable, or the outer 30 s timeout fired. |

The fetch runs on a 20 s internal budget re-checked between stages, under a 30 s outer `asyncio.wait_for` (`lcsc.py:44-59`). Stages are independent: a part with no 3D model still yields its symbol, and the missing pieces are reported in `skipped`.

### Import errors and skips

Whole-archive rejections, all `422` (`vendor_zip.py:194-195`):

| Code | Condition | Extras |
|---|---|---|
| `eda.invalid_archive` | Not a readable zip or symbol library. | — |
| `eda.archive_too_large` | Over 200 members, or over 50 MiB uncompressed — checked against the central directory before anything is decompressed, and again against the real inflated size. | `max_members` / `max_bytes` |
| `eda.legacy_format` | The archive carries only a KiCad 5 `.lib` symbol library. The message names the fix: `kicad-cli sym upgrade <file>.lib`. | — |
| `eda.no_entries` | Nothing importable. | `skipped` (first 20) |
| `eda.multiple_symbols` | Part-bound only: several symbols and none unambiguously this part's. | `symbol_count`, `symbol_names` |
| `eda.multiple_footprints` | Part-bound only: several footprints and the symbol names none of them. | `footprint_count`, `footprint_names` |

Anything else that fails is a **note, not an error** — the member is listed in `skipped` and the rest still imports. The reason strings are stable and rendered verbatim by the frontend (`vendor_zip.py:124-136`, `importer.py:67-72`, `lcsc.py:68-73`), e.g. `unsupported file type`, `file exceeds the size limit for its type`, `legacy KiCad 5 symbol library — convert it with kicad-cli`, `library entry not wired to this part — import as a library to keep it`, `3D model reference dropped — the archive did not carry this file`.

**Audit** — an import writes one row per created entry, up to 20; past that it collapses to a single `eda_library.imported` row against the workspace with comment `vendor=…,symbols=…,footprints=…,datafiles=…` (`eda_import.py:106-132`). The two part-bound imports additionally always write `part_eda.imported` against the part, and `part_eda.cad_override` (comment `slots=…;reason=…`) when an `override_reason` actually attached a governed slot.

### Parametric-category enforcement

Source: `backend/app/domain/eda/cad_enforcement.py`. A part is **parametric** when its category tree resolves a **hosted** default symbol (`symbol_source: "category"`), or carries a package map at any level. A text-only `default_symbol_ref` does not count. The category **governs**:

- the **symbol** — when the tree resolves a hosted default symbol;
- the **footprint** — when the part's `package` spec matches the package map (`footprint_source: "package_map"`). An unmapped package still takes a per-part footprint.

| Write path | Governed slot without `override_reason` | With `override_reason` |
|---|---|---|
| `POST /api/parts/{id}/eda/import`, `…/fetch-lcsc`, MCP `import_vendor_zip` / `fetch_lcsc` / `upload_eda_asset` with `part_id` | File stored as a library entry, slot left empty, reported in `inherited`. | Attached (empty slots only unless `overwrite`), reported in `overridden`, audited `part_eda.cad_override`. |
| `PUT /api/parts/{id}/eda`, MCP `set_part_eda` | 422 `eda.override_reason_required` for a **new** value; the held value round-trips. | Written, audited `part_eda.cad_override`. |

3D and SPICE models are never governed. A non-parametric part behaves exactly as before. The same parametric categories add built-in spec requirements to the part policy — see [part-policy § parametric categories](part-policy.md#parametric-categories).

## Client configuration

### `GET /api/eda/kicad-setup`

Everything needed to write a `.kicad_httplib` file, minus the token.

**Response** — `200 OK`

```json
{ "data": { "root_url": "https://…/kicad-api", "categories_ttl": 600, "parts_ttl": 60,
            "pcm_repository_url_template": "https://…/kicad-api/pcm/PASTE_YOUR_READONLY_TOKEN/repository.json",
            "pcm_package_identifier": "com.stockmanager.<32 hex>",
            "pcm_spice_path_variable": "STOCKMGR_SPICE",
            "pcm_spice_path_value": "${KICAD8_3RD_PARTY}/resources/com_stockmanager_<hex>/spice",
            "read_only_note": "…", "mcp_url": "https://…/mcp", "mcp_note": "…",
            "example": { "meta": { "version": 1.0 }, "name": "…", "source": { … } } },
  "status": { … } }
```

The plaintext of a token exists exactly once, in the response that minted it, so the server cannot hand out a ready-to-use file — `example.source.token` is the literal `PASTE_YOUR_TOKEN_HERE` and the settings page merges the real value in client-side (`web/src/routes/settings/KicadSetup.tsx`).

`example.meta.version` is a JSON **number**. Quoting it makes the file unloadable, which is why the frontend builds the download from a template rather than `JSON.stringify` (`KicadSetup.tsx::buildHttpLibFile`).

`mcp_url` is `null` when the server runs with `MCP_ENABLED=false`, which unmounts `/mcp` entirely ([ADR-0030](../adr/0030-mcp-server-surface.md)).

For the file format itself and the two KiCad refresh caveats, see [tokens § Using a token with KiCad](tokens.md#using-a-token-with-kicad). For what the URLs in this payload serve, see [kicad](kicad.md).

**Notes**

- Source: `backend/app/api/routes/eda.py:615-699`

## Serving stored files

### `GET /api/eda/files/{ws_id}/{filename}`

Stream a stored library file. `filename` is the content-addressed `{sha256}.{ext}`.

**Not the envelope** — this returns the bytes. `Cache-Control: public, max-age=31536000, immutable` (the content hash is in the URL), `X-Content-Type-Options: nosniff`, media type always `application/octet-stream`.

**Never inline.** A `.kicad_sym` is attacker-supplied text on our own origin; rendering it in a tab would be a same-origin XSS. `Content-Disposition: attachment` always; the optional `?name=` query (max 120) supplies a filename for the Save-As dialog, filtered to ASCII alphanumerics plus `. _ -` because Unicode blows up Starlette's latin-1 header encoding with a 500 (`eda.py:886-892`).

**Errors** — `404` `eda.file_not_found` when `ws_id` is not the caller's workspace or the file is absent; `400` `eda.invalid_filename` when the name carries a separator or a leading dot.

**Notes**

- Source: `backend/app/api/routes/eda.py:845-899`
- Layout: `{UPLOAD_DIR}/eda/{ws_id}/{sha}.{ext}` (`backend/app/domain/eda/storage.py:12`)

## 2D previews

### `GET /api/eda/symbols/{symbol_id}/preview.svg`
### `GET /api/eda/footprints/{footprint_id}/preview.svg`

Return the entry rendered to SVG **by kicad-cli**, so it is drawn exactly as KiCad draws it. The CAD tab embeds these; nothing else consumes them.

**Not the envelope** — these return a raw `image/svg+xml` body, like `/files/` above.

**How it renders.** The stored `.kicad_sym` / `.kicad_mod` are handed to `kicad-cli … export svg` running in the `kicad-render` sidecar (see `render/`), and the SVG is cached content-addressed at `{UPLOAD_DIR}/eda/{ws}/preview/{sha}.{tag}.svg` (`backend/app/domain/eda/render.py`). This replaced an in-browser viewer (KiCanvas) that dropped pins on complex symbols and crashed on KiCad-9 footprints — see ADR-0032. The sidecar is hit once per unique entry; every later request is served from the cache.

**Rendered via `<img>`, not inlined.** The SVG is generated from attacker-supplied stored geometry and served from our own origin. An SVG placed in the document can execute script; the frontend loads it in an `<img>`, which never does. That plus `nosniff` is the XSS defence (`web/src/components/eda/SvgPreview.tsx`).

**Headers** — `Cache-Control: private, max-age=300`, `X-Content-Type-Options: nosniff`, media type `image/svg+xml`. `private` rather than `public` because the URL is keyed by row id rather than by content, so what it returns changes when the entry is renamed or re-uploaded, and because the response is workspace-scoped.

**Archived entries preview.** `get_entry` includes them and the restore flow depends on it — deciding whether to bring an archived symbol back means seeing what it is. This surface is read-only, so showing it costs nothing.

**Errors** — `404` `eda_symbol.not_found` / `eda_footprint.not_found` for an unknown id or one in another workspace; `503` `eda.preview_unavailable` when the render sidecar is unreachable or could not render (the app degrades, never 500s); `413` `eda.file_too_large` for a pathologically large SVG.

**Rate limit** — `120/minute` per workspace. Generous because the UI fires a preview on every selection change and the 300 s private cache absorbs remounts; it exists to bound the one thing these routes do that a list read does not, which is a cold render — a blocking call to the sidecar's kicad-cli — on the single uvicorn worker prod runs.

**Notes**

- Route source: `backend/app/api/routes/eda.py` — the "2D preview images" section
- Render client + cache: `backend/app/domain/eda/render.py`
- Render sidecar: `render/` (`render/README.md`)
- Rationale for the switch: [ADR-0032](../adr/0032-server-side-kicad-cli-2d-rendering.md)

## 3D model preview

### `GET /api/eda/datafiles/{datafile_id}/preview.glb`

Return a STEP datafile tessellated to a glTF binary (GLB) the CAD tab's three.js viewer can draw. No browser renders STEP; KiCad shows 3D through its OCC viewer, so this does the web equivalent — convert once, server-side, cache, and hand the browser a mesh.

**Not the envelope** — the body is a `model/gltf-binary`, like `/files/` above.

**STEP only, by design.** This route converts STEP (`.step`/`.stp`) and nothing else. WRL is already a mesh three.js reads natively (`VRMLLoader`), so the frontend fetches a `.wrl` straight from `GET /api/eda/files/{ws}/{sha}.wrl` and branches on kind — converting it here would spend CPU and cache for no gain. SPICE is not 3D. Both non-STEP kinds answer `422 eda.preview_unavailable`.

**The converter.** `cascadio` (an in-process OpenCASCADE binding, MIT, shipping manylinux wheels — no apt OCC). It is wrapped so a corrupt or unconvertible STEP is a `422`, never a `500`: on bad input it returns no glTF, which the wrapper detects. Source in `backend/app/domain/eda/preview3d.py`.

**Caching.** The GLB is content-addressed at `{UPLOAD_DIR}/eda/{ws}/preview/{source_sha}.{CACHE_TAG}.glb`, where `CACHE_TAG` encodes the converter identity — a converter bump lands on a new filename and the stale one is pruned rather than served. A cache hit skips the conversion entirely. The conversion runs in a threadpool (it is CPU-heavy and prod is one uvicorn worker).

**Caps.** A source over 25 MiB is refused before conversion and a GLB over 50 MiB after — both `413 eda.file_too_large`. (Uploads already cap STEP well below the source ceiling; it guards the zip-importer lane.)

**Headers** — `Cache-Control: private, max-age=300`, `X-Content-Type-Options: nosniff`, media type `model/gltf-binary`. `private` because the response is workspace-scoped and keyed by row id.

**Archived datafiles preview**, for the same reason the 2D previews do.

**Errors** — `404 eda_datafile.not_found` for an unknown id or one in another workspace; `422 eda.preview_unavailable` for a non-STEP kind or an unconvertible STEP; `413 eda.file_too_large` for the size caps; `503 eda.preview_unavailable` when the stored source blob is missing.

**Rate limit** — `30/minute` per workspace; the on-disk cache absorbs the repeats, so this bounds cold conversions.

**Notes**

- Route: `backend/app/api/routes/eda_preview3d.py`
- Converter + cache: `backend/app/domain/eda/preview3d.py`
- Frontend viewer (lazy three.js chunk): `web/src/components/eda/ModelPreview.tsx`, `web/src/components/eda/modelRenderer.ts`

## See also

- [domain/eda](../domain/eda.md) — the tables, the storage lanes, the s-expression contract
- [kicad](kicad.md) — what KiCad itself talks to
- [tokens](tokens.md) — the credential those surfaces use
- [categories](categories.md) — per-category symbol/footprint defaults
- [agents](agents.md) — non-browser clients
