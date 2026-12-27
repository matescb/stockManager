# Parts API

Audience: engineer

Parts CRUD, provider asset serving, MPN lookup, and the scan-import pipeline. Combines five routers — `parts_core`, `parts_assets`, `parts_refresh`, `parts_scan`, `parts_provider` — that all mount at `/api/parts` (`backend/app/main.py:367-392`).

## Conventions

See [API conventions](./README.md) for envelope, errors, pagination. MPN uniqueness is enforced by partial unique index `uq_parts_ws_mpn` and pre-checked here — see [ADR-0004](../adr/0004-mpn-uniqueness-per-workspace.md). Provider assets are content-addressed at `{UPLOAD_DIR}/parts/{ws_id}/{sha}.{ext}` (CLAUDE.md "Hard invariants").

## Part CRUD

### `GET /api/parts`

List parts. Two response shapes selected by query (not by route):

- Default — bare list of part objects. `?limit=N` is honoured here too (default `50`, max `200`); legacy callers that need every part must pass `?limit=200` explicitly (PR #298, issue #286).
- Cursor mode — when `?paged=true` or `?cursor=<…>` is set, returns `{ items: [...], next_cursor: string | null }`.

**Query**

| Field | Type | Notes |
|---|---|---|
| `q` | string | ILIKE match against `name`, `mpn`, `manufacturer`, `internal_part_number`, `description` (`parts_core.py:91-101`). |
| `archived` | bool | Default `false`. Toggles `archived_at IS NULL` vs `IS NOT NULL` (`parts_core.py:88`). |
| `mpn` | string | Exact match. |
| `category_id` | UUID | Filter to one category. **Includes the whole subtree by default** — see below. A category from another workspace (or one that does not exist) is `404 code=category.not_found`, never a silently empty list. |
| `include_descendants` | bool | Default **`true`**. `false` restricts the filter to an exact `category_id` match. |
| `spec_columns` | string | Comma-separated canonical spec keys to return per row (max 12). **Needs `category_id`** and is ignored without it. Validated against that category's effective spec schema — see below. |
| `sort` | string | `spec:<key>`. Orders the whole result set by that spec. Needs `category_id`; ignored without it. Anything not of that form is `422`. |
| `dir` | string | `asc` (default) or `desc`. Only meaningful with `sort`. |
| `limit` | int | Default `50`, max `200`. |
| `cursor` | string | HMAC-signed; tampering returns 400 from `decode_cursor` (`parts_core.py:85`). |
| `paged` | bool | Force the paged envelope without supplying a cursor. |

**Response — default** — `200 OK`

```json
{ "data": [ <PartOut>, … ], "status": { … } }
```

**Response — paged** — `200 OK`

```json
{ "data": { "items": [ <PartOut>, … ], "next_cursor": "…" | null }, "status": { … } }
```

`PartOut` is built by `serialize_part` (`backend/app/api/routes/_parts_shared.py`); includes `id`, `part_type`, `name`, `manufacturer`, `mpn`, `internal_part_number`, `description`, `footprint`, `notes_markdown`, `low_stock_report_quantity`, `attrition_percentage`, `attrition_min_quantity`, `default_storage_location_id`, `default_storage_mandatory`, `serialized`, `published`, `linked_provider`, `linked_external_id`, `last_refresh_at`, `updated_at`, `description_locally_edited`, `archived_at`, `on_hand`, `reserved`, `available`, `image_url`.

List rows additionally carry `provider_links`, `missing_specs`, `spec_incomplete`, `lifecycle`, `compliance`, `package_spec` and — only when `spec_columns` asked for them — `specs`; see the notes below. `updated_at` is the mixin-maintained "last change" timestamp; it needs no column of its own and is what the parts table's *Last change* column sorts on.

**Notes**

- Sort order: `name ASC, id ASC` (consistent across paged and bare paths) (`parts_core.py:107-118`).
- **Descendants are included by default** because clicking a branch node (`Passives`) and getting nothing back because every part is filed on a leaf (`Passives / Resistors`) is what makes a category tree feel broken. The descendant id set is resolved in Python from this workspace's `(id, parent_id)` rows — see [Categories API — Hierarchy](./categories.md#hierarchy). Because it is resolved per request, a reparent is reflected immediately with no denormalised path to rebuild.
- **The category predicate is applied to the statement *before* `paginate()`.** The cursor is an HMAC-signed `(name, id)` seek position over whatever statement produced the page, so filtering the returned rows instead would yield short pages and — once a page's worth of rows all failed the filter — an empty page carrying a non-null `next_cursor`, which clients read as end-of-list. Pinned by `backend/tests/test_parts_category_filter.py::test_category_filter_survives_a_page_boundary`, which asserts page *shape* (every page but the last is exactly `limit` rows) rather than mere completeness — a post-filter still reaches every row eventually.
- `image_url` comes from each part's `custom_fields(key="image_url")` row, batched via `image_urls_for_parts` (`_parts_shared.py`).
- `on_hand` / `reserved` are roll-ups via `bulk_current_quantities`; never compute outside `domain/stock/service.py` (CLAUDE.md, ledger invariant — see [ADR-0001](../adr/0001-append-only-stock-ledger.md)).
- **`provider_links` is on list rows, batched.** One `SELECT … WHERE part_id IN (…)` per page via `provider_links_for_parts` (`_parts_shared.py`), not the per-part `provider_links_for` in a loop — that would be an N+1 on the busiest endpoint in the app, and a 200-row page would fire 200 extra round-trips to render one column. `backend/tests/test_parts_list_columns.py::test_provider_links_do_not_scale_with_row_count` compares the query count for a 2-row page against a 20-row one, so any per-row query fails it.
- **`missing_specs` / `spec_incomplete` are on list rows and on detail, batched.** `missing_specs` lists the canonical spec keys this part's category says it must have and nobody supplied, in schema order; `spec_incomplete` is `missing_specs != []` and is derived rather than stored, so the two cannot disagree. The whole page costs two statements (`missing_specs_for_parts`): one for the workspace's categories, to turn `category_id` into the name path `spec_schema.category_slug_for` reads, and one for the parts' `custom_fields` narrowed to the canonical key set. Pinned by `backend/tests/test_spec_reconcile.py::test_the_list_flag_does_not_scale_with_row_count`. See [ADR-0034](../adr/0034-spec-schema.md).
- **"Supplied" means a row exists, whoever wrote it.** A `manual` or `override` value counts — the flag answers "does this part have the data", not "did a provider send it". An archived row does not. A part with **no** category gets the common schema, whose only mandatory key is `package`, so an uncategorized part reads as incomplete until it is filed.
- **`[]` and *absent* mean different things.** A list row that has no links carries `"provider_links": []` — "looked, found none". A response that never loaded them (create-part, for one) omits the key entirely; the same rule governs `missing_specs` / `spec_incomplete`, which only the list, the detail and the refresh responses carry. `PartSchema` on the frontend keeps these fields optional so both parse.
- **`lifecycle` / `compliance` are on list rows and on detail, batched (SM-004).** Same objects, same helper as MCP `get_part` — `lifecycle_compliance.for_parts` — so REST and MCP cannot disagree: `lifecycle` {`status` (active \| nrnd \| last-time-buy \| obsolete \| discontinued \| preliminary \| unknown), `raw`, `discontinued`, `end_of_life`, `source`, `refreshed_at`, optional `alternates`} and `compliance` {`rohs`, `reach`, `eccn`, `hts`, `msl`, `source`, `refreshed_at`, optional `alternates`}. An unknown status (or an all-unknown compliance block) carries `reason`: `never_fetched`, `provider_silent` (with `note`) or `unrecognised`. Read-only: derived from the rows the provider refresh stored. The whole page costs two statements (custom-field rows + provider links), with no flag: netsch's MPN lookup (`?mpn=`) reads lifecycle off the hit without a second request, and the frontend `PartSchema` takes both keys as optional passthrough objects. Create-part does not load them and omits both keys. Pinned by `backend/tests/test_parts_rest_lifecycle.py` (REST == MCP for a DigiKey part, a Mouser-only `provider_silent` part and an unlinked `never_fetched` part). Field semantics: `backend/app/domain/parts/lifecycle_compliance.py`.
- **`package_spec` is on list rows and on detail (edaflow SM-016).** `{"package": str | null, "case": str | null}`: the stored `package` spec (the canonical key every provider's "Package / Case" lands in, ADR-0034) and a hand-entered `case`, always both keys, null when the part has none. Stored values only — no provider call. Its own key because `specs` already means the `?spec_columns=` cells. netsch NS-026 reads it to compare the case size with the footprint. Pinned by `backend/tests/test_parts_rest_package_spec.py`.
- **`prices` is on list rows and on detail (edaflow SM-017).** The stored price ladders as numbers: `[{provider, source, currency, breaks: [{min_qty, unit_price}], refreshed_at, unparsed}]`, `[]` when none, newest `refreshed_at` first. Read back from the `Unit price (N+)` rows a refresh stores (DigiKey `"0.5040 CZK"`, Mouser `"0,017 €"`); `source` is `primary` for un-namespaced rows (provider from the row's stamp, else `linked_provider`; `refreshed_at` = `parts.last_refresh_at`) and `secondary` for `digikey:`/`mouser:` rows (`refreshed_at` = that link's `last_refresh_at`). A value the parser cannot read exactly is counted in `unparsed`, never guessed. No provider call, no conversion. `backend/app/domain/parts/services/stored_prices.py`; pinned by `backend/tests/test_parts_rest_prices.py`.
- **`provider_stock` and `jlc` are on list rows and on detail (edaflow SM-022).** `provider_stock`: `[{provider, source, kind, quantity, refreshed_at}]`, `[]` when none. `kind` is `distributor` for DigiKey/Mouser shelf stock (`In stock (qty)`) and `assembly` for JLCPCB's assembly stock (`Assembly stock (qty)`); neither is the workspace's own stock, which is `on_hand`. A stored value that is not a plain whole number gives `quantity: null` and the text in `raw`. `jlc`: `{code, library_type, assembly_stock, min_order_qty, attrition_qty, source_url, refreshed_at}` for a part linked to JLCPCB, else `null`; `code` is the link's C-number. Stored rows only, no provider call. MCP `get_part` carries the same `prices`, `provider_stock` and `jlc`. `backend/app/domain/parts/services/stored_stock.py`; pinned by `backend/tests/test_jlcpcb_provider.py`.
- **`curated_specs` is on list rows and on detail (edaflow SM-018).** `{key: value}`, `{}` when none: what MCP `get_part` calls `specs`, minus provider-namespaced keys and catalog metadata (prices, stock, lead time, RoHS). Keys as stored — canonical snake_case, plus upstream display keys (`Tolerance`) on parts `spec-normalize` has not reached. Not named `specs` because that key means the `?spec_columns=` cells.
- **`documents` / `documents_pending` are on detail only (edaflow SM-020).** Exactly what MCP `list_part_documents` returns (`documents`: stored PDFs with `id`, `kind`, `title`, `file_name`, `size_bytes`, `sha256`, `mime`, `source_url` — null for an owner upload — `retrieved_at`, `download_url`; `pending`: recorded but not yet downloaded, with `status` queued/retrying/failed), from `domain/parts/services/documents.py::list_part_documents`. `download_url` serves the bytes to a Bearer token. Reading never fetches. Not on list rows: a document without a recorded hash is hashed from disk.
- Every per-row extra is assembled by `serialize_part_rows` (`_parts_shared.py`): one query each for image URLs, on-hand, reserved, provider links, spec-column values, two for spec completeness and two for lifecycle / compliance and one for `package_spec`, for the whole page.

#### Per-category spec columns

`?spec_columns=resistance,tolerance` adds one block per row:

```json
"specs": {
  "resistance": { "value": "10 kΩ", "value_num": "10000" },
  "tolerance":  { "value": null,    "value_num": null }
}
```

- **Only the requested keys, and all of them.** A key with no live
  `custom_fields` row comes back with both fields `null` rather than being
  omitted — otherwise a blank cell would be indistinguishable from a column
  the request never asked for. With no `spec_columns` the key is **absent**,
  so the response is byte-identical to what it was before this feature
  (pinned by `tests/test_spec_columns.py::test_no_spec_columns_means_no_specs_key`).
- **`value_num` is a fixed-point string**, the SI base-unit number behind
  `value` — `Numeric(36,18)` is exact and a JS double is not. Sort and
  range-filter it server-side; never compare it in JS. Same serialization as
  `GET /api/custom-fields/by-object/...` (both go through
  `domain/custom_fields/serialize.py::value_num_out`).
- **One query for the whole page**, via
  `spec_columns.specs_for_parts` — twelve columns over a 200-row page is
  2,400 values, so anything per-row or per-cell is a non-starter. Rows of any
  `source` count (a value the user typed is still the value); archived rows
  do not. Pinned by
  `tests/test_spec_columns.py::test_spec_values_do_not_scale_with_row_count`.
- **Validation.** Every key must be in the category's effective spec schema
  (see [Categories API](./categories.md#get-apicategoriesidspec-schema));
  one that is not is `422 code=category.unknown_spec_key` with the offending
  `key`. Over 12 is `422 code=category.too_many_spec_columns`. Repeats are
  deduped rather than doubling the payload.

#### Sorting by a spec

`?sort=spec:resistance&dir=desc` orders the **whole result set**, not the
returned page:

- The query LEFT JOINs the live `custom_fields` row for that key and orders
  `value_num <dir> NULLS LAST, value <dir> NULLS LAST, parts.id ASC`.
  `value_num` first so `10 kΩ` sorts before `100 kΩ` instead of after it the
  way the display strings would; `value` second so a unitless key
  (`package`, `dielectric`) still sorts alphabetically rather than
  collapsing into one NULL block. A part without the spec is last **both
  ways** — it belongs at the end of the list however it is ordered.
- The cursor carries the full `(value_num, value, id)` seek position **and
  a signed `scope`** naming which sort it belongs to — the key, the
  direction, and the category filter (`core/pagination.py::paginate_keyset`).
  The seek values alone cannot identify their own sort: `10000` is a legal
  `resistance` and a legal `voltage_rating`, and the same pair read
  backwards is a legal descending seek. A cursor from any other sort is
  **`400`**, not a silent restart at page one: a client that keeps paging
  appends what it gets to what it has, so restarting would show page one
  twice and never reach the end. `q`, `mpn` and `archived` are deliberately
  **not** in the scope — they narrow the row set without changing the
  ordering, so a cursor across a change to one of them gives a shorter walk
  rather than a wrong one, and putting them in would 400 the common case of
  typing in the search box mid-scroll.
- **The ordering is not delivered by an index, and cannot be.** Measured,
  the plan is `Limit -> Sort (top-N heapsort) -> Hash Right Join` over a
  seq scan of each table, at both sizes below;
  `ix_custom_fields_ws_key_value_num` is never used.

  | workspace | exec |
  |---|---|
  | 400 parts, 400 spec rows | 0.35 ms |
  | 20,400 parts, 20,400 spec rows | 18.5 ms |

  The reason is the OUTER join rather than the index's shape: a part with
  no `custom_fields` row for the key has no row to index and still has to
  sort into the NULLS-LAST tail, so the full ordering only exists *after*
  the join. This is an **accepted** cost at the size any workspace here
  is. If a category ever holds tens of thousands of parts, the next step is
  a composite `(workspace_id, key, value_num, object_id) WHERE archived_at
  IS NULL` as a new migration — which makes the join side index-only and
  lets the non-NULL prefix be read in order — plus a query shaped so that
  prefix drives. Pinned by
  `tests/test_spec_columns.py::test_the_spec_sort_plan_is_a_scan_and_a_sort`.
- **With no `sort`, the category's saved `list_sort` applies** (resolved up
  `parent_id`). That is the only way this endpoint behaves differently from
  before the feature, and only for a category somebody has configured. A
  saved sort whose key the category's schema no longer has is dropped rather
  than raising — the caller did not ask for it, and a stale default must not
  make the category unreadable.
- A unitless **count** key (`pin_count`, `positions`, …) has no `value_num`,
  so it sorts as text. `numeric` on the spec-schema payload is an alignment
  hint, not a promise about the sort.

- Source: `backend/app/api/routes/parts_core.py`,
  `backend/app/domain/parts/services/spec_columns.py`.

### `POST /api/parts`

Create a new part.

**A part with an MPN is linked or refused** (owner's rule, 2026-11-28 —
`domain/parts/services/link_on_create.py`). After the row is written, the MPN
goes through `catalog_lookup` (reusing this workspace's cached answer; quota
reserve and pacing as for agents), and every distributor with an EXACT match is
applied with `refresh_part(stored_answer_only=True)`: the primary claims the
part (filling only fields the request left empty), a secondary adds its link.
No exact match anywhere → `422 part.not_available_from_providers` with
`providers: [{provider, answer}]`; a distributor that could not answer and no
match → `503` with its code (`provider.pacing`, `rate_limited`, …). Either way
nothing is created. No MPN, or no distributor configured in the workspace →
created `local` as before. Pinned by
`backend/tests/test_create_part_links_provider.py`.

**Request** — `PartIn`. Notable fields:

| Field | Type | Required | Notes |
|---|---|---|---|
| `name` | string | one of name/mpn | Defaults to `mpn` when blank (`parts_core.py:153-154`). |
| `mpn` | string | one of name/mpn | |
| `part_type` | string | yes | `"linked"`, `"local"` (the default), `"meta"`, `"sub_assembly"`. `linked` / `local` are re-derived from `linked_provider` on every link and unlink — see [part_type](../domain/parts.md#part_type). |
| `manufacturer`, `internal_part_number`, `description`, `footprint`, `notes_markdown` | string | no | |
| `low_stock_report_quantity`, `attrition_percentage`, `attrition_min_quantity` | numeric | no | |
| `default_storage_location_id` | UUID | no | Validated to belong to this workspace via `assert_in_workspace` (`parts_core.py:176-180`). |
| `default_storage_mandatory`, `serialized` | bool | no | |

**Response** — `201 Created`, body is the serialised part with `on_hand=0, reserved=0`, plus `name_generated`: true when the part's category is parametric and the supplied name was replaced by the generated one ([no project roles in names](../domain/parts.md#no-project-roles-in-names)).

**Errors**

- `422` — neither `name` nor `mpn` supplied (`parts_core.py:148-152`).
- `409 Conflict` — pre-check found another live part in this workspace with the same `mpn`. Body includes `existing_id`, `existing_name` (`parts_core.py:156-170`). See [ADR-0004](../adr/0004-mpn-uniqueness-per-workspace.md).
- `422 part.name_has_role` — outside a parametric category, the name carries a project role (`- decoupling`, `for <project>`, `R12`, `VCC_3V3`). Body adds `role`, `rule`, `suggested_name`, `hint`. Put the role on the project BOM line.
- `422 part.policy_violation` — the body fails a `when="create"` rule of the workspace part policy. Top-level `missing` lists each unmet rule; dry-run with `POST /api/parts/validate` first. See [part-policy](part-policy.md).

**Notes**

- Source: `backend/app/api/routes/parts_core.py:138-207`.

### `GET /api/parts/{part_id}`

Fetch a single part. Includes archived rows so the detail page can still render (`parts_core.py:212-218`).

**Response** — `200 OK` — `PartOut` with on-hand / reserved roll-ups, `provider_links`, `missing_specs` / `spec_incomplete`, `lifecycle` / `compliance` identical to MCP `get_part`'s, and `package_spec` (see the list notes above).

**Errors** — `404 part.not_found` (`_parts_shared.py:95-102`).

**Notes**

- Source: `backend/app/api/routes/parts_core.py:210-218`.

### `PATCH /api/parts/{part_id}`

Update part fields.

**Request** — `PartPatch` (partial). Plus:

| Field | Type | Notes |
|---|---|---|
| `unlink_provider` | bool | Pop-only flag. Clears `linked_provider`, resets `last_refresh_at` and `description_locally_edited`, demotes provider/override custom_fields to `manual` (`parts_core.py:261-280`). |

Dropping the link also re-derives `part_type`: a `linked` part becomes `local`. `meta` and `sub_assembly` are left alone. The transition writes its own `part.type_synced` audit row, commented `part_type: linked→local`, alongside the route's `part.updated` row (`backend/app/domain/parts/part_type.py`).

**Errors**

- `404 part.not_found` — refuses archived parts on writes (BE2-016) (`_parts_shared.py:88-103`).
- `400` — for a `linked_provider != null` part, attempting to change `manufacturer` or `mpn` without `unlink_provider=true` (`parts_core.py:231-237`).
- `404 storage.not_found` — `default_storage_location_id` doesn't belong to this workspace (via `assert_in_workspace`).
- `422 part.name_has_role` — a CHANGED `name` carries a project role, as on create. An unchanged name is never checked. In a parametric category a changed name is replaced by the generated one instead, and the response says `name_generated: true`.

**Notes**

- Editing `description` on a linked part flips `description_locally_edited=true` (`parts_core.py:241-246`).
- Source: `backend/app/api/routes/parts_core.py:221-287`.

### `POST /api/parts/{part_id}/archive`

Soft-archive (`archived_at = now`).

**Response** — `200 OK`, `data: null`, `message: "archived"`.

**Notes**

- Uses `require_resource_access(role="admin")` so non-admins probing a foreign workspace's id get `404` rather than `403` (`parts_core.py:297-312`, BE2-009).
- Logs polymorphic counts (attachments, custom_fields, tag_links) and emits audit row `part.archived` (`parts_core.py:316-344`).
- Source: `backend/app/api/routes/parts_core.py:297-345`.

### `POST /api/parts/{part_id}/restore`

Clear `archived_at`. Same admin gate as archive. Emits `part.restored`.

**Notes**

- Source: `backend/app/api/routes/parts_core.py:348-367`.

### `POST /api/parts/bulk-delete`

Soft-archive a list of parts.

**Request** — `BulkDeleteIn`

| Field | Type | Required |
|---|---|---|
| `part_ids` | UUID[] | yes |

**Response** — `200 OK`

```json
{ "data": {
    "archived_ids": [ … ],
    "already_archived_ids": [ … ],
    "not_found_ids": [ … ]
}, "status": { "category": "ok", "message": "archived <N>" } }
```

**Notes**

- Gated `require_role("admin")` (`parts_core.py:370`).
- Rate limit: `30/minute` per workspace (`parts_core.py:371`).
- Cross-workspace ids land in `not_found_ids` deliberately indistinguishably from truly missing ids (`parts_core.py:386-395`).
- Hard-deletion is intentionally not exposed because of FK cascades into `stock_entries`, `lots`, `order_entries`, `bom_entries` (`parts_core.py:381-383`).
- Source: `backend/app/api/routes/parts_core.py:370-441`.

## Bag-signature lookup

### `GET /api/parts/by-bag-signature/{signature}`

Return the most recent stock_entry whose `bag_signature` matches; used by the inline "Found bag" UI in scan-import.

**Path**

| Field | Type | Notes |
|---|---|---|
| `signature` | string | 64-char lowercase hex; otherwise returns `data: null` without querying (`parts_core.py:447-449`). |

**Response** — `200 OK`

```json
{ "data": { "part_id": "…", "lot_id": "…" | null, "storage_location_id": "…" | null, "quantity": 25 } | null, "status": { … } }
```

**Notes**

- Source: `backend/app/api/routes/parts_core.py:452-480`.
- See CLAUDE.md "bag_signature" invariant.

## Stock & lots roll-up

### `GET /api/parts/{part_id}/stock`

Return a per-(storage, lot) breakdown plus a total.

**Response** — `200 OK`

```json
{ "data": {
    "total_on_hand": 250,
    "rows": [ { "storage_location_id": "…" | null, "lot_id": "…" | null, "quantity": 100 }, … ]
}, "status": { … } }
```

**Notes**

- Includes archived parts (`parts_core.py:485`).
- Source: `backend/app/api/routes/parts_core.py:483-499`.

### `GET /api/parts/{part_id}/lots`

List lots for the part.

**Response** — `200 OK` — array of `{ id, name, serial_number, purchase_quantity, purchase_unit_cost, purchase_currency, expiration_date, comments, parent_lot_id, source_type, created_at }` (`parts_core.py:511-528`).

**Notes**

- Sorted `created_at DESC`.
- Source: `backend/app/api/routes/parts_core.py:502-528`.

## Substitutes

### `POST /api/parts/{part_id}/substitutes`

Add a substitute binding.

**Request** — `SubstituteIn`

| Field | Type | Required | Notes |
|---|---|---|---|
| `substitute_part_id` | UUID | yes | |
| `direction` | string | no | `one_way` or `bidirectional` (default). |
| `relation` | string | no | SM-012: `pin-compatible`, `footprint-compatible` or `functional`. |
| `evaluation` | string | no | SM-012: `not-evaluated` (default), `evaluated-ok` or `rejected`. |
| `evidence` | string | no | SM-012: free reference (e.g. `SIM-012`), max 500 characters. |

Setting any of the SM-012 fields stamps `evaluated_by` / `evaluated_at`.

**Errors** — `404 part.not_found` if either side is archived or absent (`parts_core.py:537-538`).

**Notes**

- Source: `backend/app/api/routes/parts_core.py:531-540`.

### `GET /api/parts/{part_id}/substitutes`

List substitutes (allowed on archived parts). Each item: `part_id` (the
substitute), `direction`, `relation` (or `null`), `evaluation`, `evidence`,
`evaluated_by`, `evaluated_at` (UTC ISO-8601).

### `PATCH /api/parts/{part_id}/substitutes/{substitute_id}`

Set the evaluation record on one link (SM-012) — `SubstitutePatch`:
`relation`, `evaluation`, `evidence`, all optional with merge semantics (an
omitted field is untouched; `relation: null` / `evidence: null` clears;
`evaluation` cannot be null). Any change stamps `evaluated_by` /
`evaluated_at` and writes one `part.substitute_evaluated` audit row (field
names + new state, never the evidence text); a no-op writes nothing. Returns
the link in the GET shape.

**Errors** — `404 part.not_found`; `404 part.substitute_not_found` (no link
`part_id → substitute_id` in this workspace); `422` for a value outside the
vocabularies.

- Source: `backend/app/api/routes/parts_relations.py`,
  `backend/app/domain/parts/services/substitutes.py`.

**Notes**

- Source: `backend/app/api/routes/parts_core.py:543-547`.

### `DELETE /api/parts/{part_id}/substitutes/{substitute_id}`

Remove a binding (allowed on archived parts so dead bindings can be cleaned up).

**Notes**

- Source: `backend/app/api/routes/parts_core.py:550-558`.

## Meta-part members

### `GET /api/parts/{meta_id}/members`

List the members of a meta-part.

**Notes**

- Source: `backend/app/api/routes/parts_core.py:564-572`.

### `POST /api/parts/{meta_id}/members`

Add a member.

**Request** — `MetaMemberIn`

| Field | Type | Required |
|---|---|---|
| `member_part_id` | UUID | yes |

**Response** — `201 Created` (or `200 OK` if already linked — see notes).

**Errors**

- `400` — meta part is not `part_type="meta"` (`parts_core.py:578-579`).
- `400` — `member_part_id == meta_id` (`parts_core.py:581-582`).
- `400` — member is itself a meta part (`parts_core.py:583-584`).

**Notes**

- Idempotent: existing binding returns `200 OK` with the existing row (`parts_core.py:585-595`).
- Source: `backend/app/api/routes/parts_core.py:575-599`.

### `DELETE /api/parts/{meta_id}/members/{member_id}`

Remove a member binding (allowed on archived meta).

**Notes**

- Source: `backend/app/api/routes/parts_core.py:602-609`.

## Replace part across projects

### `POST /api/parts/{part_id}/replace-in-projects`

Repoint every matching BOM line from `{part_id}` to a replacement part
across some or all of the workspace's projects, in one transaction
(mirrors PartsBox's replace-across-projects action).

**Request** — `ReplaceInProjectsIn`

| Field | Type | Required | Notes |
|---|---|---|---|
| `target_part_id` | UUID | yes | The replacement part. Must be a live (non-archived) part in the workspace. |
| `project_ids` | UUID[] | no | Limit the replacement to these projects. Omitted or empty ⇒ every **active** project in the workspace. Max 1000. |

Every `project_entries` row with `part_id == {part_id}` inside the
selected projects is updated to `target_part_id`. The path part (source)
may be archived — you commonly replace *because* a part was retired — so
it is resolved with `include_archived=True`; the target must be live
(binding an archived part into a BOM is the BE2-016 vector guarded on the
add/patch/match-entry routes).

`project_entries` has no `(project_id, part_id)` uniqueness constraint, so
no BOM line is skipped or merged — every matching line is repointed.

**Response** — `200 OK`

```json
{ "data": { "updated_entries": 3, "affected_projects": 2 }, "status": {"category": "ok", "message": "OK"} }
```

`updated_entries` is the total number of BOM lines repointed;
`affected_projects` counts the distinct projects that had at least one
line changed.

**Errors**

- `400` (`part.replace_same_target`) — `target_part_id == {part_id}`.
- `404` — source part, target part, or any named `project_ids` entry is
  not in the caller's workspace (or the target is archived). The whole
  operation rolls back — no partial writes.

**Audit**

- One `project.part_replaced` row per affected project
  (`target_ids=[project_id, source_id, target_id]`, `comment="entries=N"`).
- One `part.replaced_in_projects` summary row on the source part
  (`comment="projects=N entries=M"`).

**Notes**

- Route: `backend/app/api/routes/parts_relations.py`.
- Service: `backend/app/domain/projects/replace_part.py::replace_part_in_projects`.

## Part activity feed

### `GET /api/parts/{part_id}/activity`

Combined timeline of stock entries plus synthetic `part_created` / `part_updated` items.

**Query**

| Field | Type | Notes |
|---|---|---|
| `limit` | int | `_DEFAULT_LIMIT`/`_MAX_LIMIT` from `_activity.py`. TODO(verify): the exact integer values. |
| `before_occurred_at` | ISO-8601 | Cursor timestamp; missing returns the head page (`parts_core.py:619`). |
| `before_id` | UUID | Cursor tiebreak. |

**Response** — `200 OK` — built by `build_activity` (`backend/app/api/routes/_activity.py`); shape includes the merged item array plus paging metadata. Synthetic events are only included on the head page (`parts_core.py:666`).

**Errors**

- `422` — `before_occurred_at` is not parseable ISO-8601 (`parts_core.py:629-631`).

**Notes**

- Allowed on archived parts (`parts_core.py:623`).
- Source: `backend/app/api/routes/parts_core.py:612-669`.

## Provider assets

### `GET /api/parts/assets/{ws_id}/{filename}`

Serve a content-addressed provider asset. Served with `Cache-Control: public, max-age=31536000, immutable` and `X-Content-Type-Options: nosniff` (`parts_assets.py:92-98`).

**Path**

| Field | Type | Notes |
|---|---|---|
| `ws_id` | UUID | Must equal the caller's current workspace, else `404` (`parts_assets.py:63-64`). |
| `filename` | string | Flat name, no `/`, `\`, or leading `.` (`parts_assets.py:70-71`). |

**Query**

| Field | Type | Notes |
|---|---|---|
| `name` | string ≤ 120 | Save-As filename for the `Content-Disposition` header (`parts_assets.py:99-110`). |

**Response — image extensions** (`jpg`, `jpeg`, `png`, `gif`, `webp`) — served `inline`. Datasheets (`pdf`) and unknown extensions (served as `application/octet-stream`) are forced `attachment` (`parts_assets.py:42-50`, `parts_assets.py:90-114`).

**Errors**

- `404` — wrong workspace, file missing on disk (`parts_assets.py:63-84`).
- `400` — invalid filename (`parts_assets.py:70-76`).

**Notes**

- SVG is intentionally excluded from the inline list (SEC2-006 / SEC2-011) (`parts_assets.py:41-50`).
- Source: `backend/app/api/routes/parts_assets.py:53-122`.

### `POST /api/parts/{part_id}/refresh-from-provider`

Re-run an MPN lookup against this part, normalise the payload onto the per-category spec schema, and reconcile its `source='provider'` custom_fields (insert / update / archive / delete). Also files an **uncategorized** part from the provider's own taxonomy.

**Query params**

| Param | Meaning |
|-------|---------|
| `provider` | Which configured provider to refresh from. Omitted, or naming the workspace's own `parts_provider`, runs the PRIMARY flow. Any other known provider runs as a SECONDARY. |
| `external_id` | JLCPCB only: the part's JLC C-number (`C1525`; case and spaces ignored). JLC cannot be searched by MPN, so this is how a part is linked to it, or re-linked to another number. Without it, a JLCPCB refresh uses the C-number on the part's existing link. `400 part.provider_missing_code` when there is neither; `422 part.provider_bad_code` for a value that is not a C-number, or for `external_id` on a provider searched by MPN. Nothing is called in either case. |
| `stored_answer` | `true` applies the answer this workspace's MCP `catalog_lookup` already fetched for the part's MPN (held in process for 24 h) instead of calling the provider (edaflow SM-017 follow-up): no metered call, no asset download (the datasheet cron fetches later), exact MPN match only, and `last_refresh_at` is the answer's fetch time. `409 part.provider_no_stored_answer` when there is none — expired, or the service restarted since. Pinned by `backend/tests/test_refresh_from_stored_answer.py`. |

The two tiers differ in what they may write — see ADR-0031.

- **Primary** — always touches `manufacturer`, `mpn`, `footprint` (and `description` when not locally edited), sets `parts.linked_*`, and owns the un-namespaced catalog and optional custom fields. A hit also re-derives `part_type`: a `local` part becomes `linked` and gets a `part.type_synced` audit row. `meta` and `sub_assembly` are left alone.
- **Secondary** — writes **no part column at all** except a NULL `category_id` (see below). It records a `part_provider_links` row and its catalog / optional custom fields under its own `"{provider}:"` prefix: `{provider}:source_url`, `{provider}:datasheet_url`, `{provider}:category`, and one `{provider}:{key}` per unrecognised upstream spec. Assets are not downloaded; the upstream URL is stored as-is.
- **Both tiers write CANONICAL spec keys un-namespaced** (`resistance`, not `mouser:Resistance`), with a parsed display value and a `value_num` sidecar, and stamp `custom_fields.provider` with who wrote them. This is the A3 change: "load the specs from DigiKey and Mouser" is meaningless while a secondary's parametric data sits under a prefix nothing reads. See [ADR-0034](../adr/0034-spec-schema.md).

**Response — found** — `200 OK`

```json
{ "data": {
    "found": true,
    "provider": "mouser",
    "summary": { "added": 3, "updated": 2, "removed": 1, "skipped": 0, "archived": 4 },
    "category_suggestion": "Capacitors / Ceramic",
    "link": { "provider": "mouser", "external_id": "…", "source_url": "…", "last_refresh_at": "…" },
    "part": <PartOut>
}, "status": { … } }
```

**Response — no match** — `200 OK` with `{ "found": false, "message": "…", "provider": "mouser" }`. No link row is created for a miss.

**Errors**

- `400` — part has no MPN.
- `400` `part.provider_not_configured` — no primary provider, or no credentials for the named secondary (the body carries `provider`).
- `422` `part.provider_unknown` — a provider name `make_provider` doesn't know.
- `400` `part.provider_missing_code` / `422` `part.provider_bad_code` — JLCPCB, see `external_id`.

**JLCPCB** (edaflow SM-022) is a secondary that knows parts only by its C-number. Its answer is not checked against the part's MPN: whoever chose the number made that call. It writes these catalog rows, all under `jlcpcb:`: `JLC P/N`, `Assembly stock (qty)` (JLC's **assembly** stock: not LCSC's, not the workspace's own), `Library type` (`basic` / `preferred` / `extended`), `Minimum order (qty)`, `Attrition (qty)`, and `Unit price (N+)` in USD. It writes no canonical spec and no part column (not even a NULL category). The link's `external_id` is the C-number. Only JLC's component-read endpoints can be reached (`providers/jlcpcb.py::_ALLOWED_PATHS`); nothing can order or pay.

**Notes**

- Rate limit: `60/minute` per workspace.
- Uses `lookup_fresh` (not the cache) because the operator explicitly asked.
- Every upstream key lands in exactly one of four buckets (`spec_schema.normalise`): **canonical** (the per-category schema — parsed, un-namespaced, `provider`-stamped), **catalog** (price / stock / packaging — Sourcing tab, key and namespace unchanged), **optional** (anything else parametric — kept verbatim under its upstream name, so ICs and connectors lose nothing) and **dropped** (junk).
- Reconciliation rules per key:
  - absent → insert as `source='provider'`.
  - existing `source='provider'` → update value, **if** this provider outranks the one recorded on the row. Precedence is `digikey` > `mouser` > anything else; a NULL `provider` is unclaimed and any provider may take it. So a Mouser refresh never overwrites a DigiKey value, whichever ran last.
  - existing `source='manual'` → leave alone (user owns it).
  - existing `source='override'` → leave value, refresh `original_value` so Restore reverts to current upstream.
  - junk key (TARIC, ECCN, MSL, HTS…) or a `-` / empty value → never written; an existing row for one is **archived**, not deleted, and counted in `summary.archived`.
- **Non-interference:** the trailing "delete rows absent from my payload" pass is bounded by `provider_fields.py::provider_wrote_custom_field_row`. For a canonical key ownership is `custom_fields.provider`, strictly — an unstamped row is nobody's, so a secondary cannot delete what the A5 backfill has not stamped. For every other key it is the ADR-0031 namespace rule, so a new primary still prunes the old one's bare rows and unlinking a demoted one leaves the part's image and datasheet alone.
- `summary.skipped` counts secondary fields dropped because the namespaced key would overflow `custom_fields.key` (varchar 256) — the prefix adds characters to an upstream name we don't control, and truncating a key would collide two attributes onto one row. Always `0` on the primary path, which writes bare keys.
- **Category.** A part whose `category_id` is NULL is filed from the provider's category string via `spec_schema.category_for_provider` → `categories/service.py::resolve_category_path_or_root`. A category the user chose is never overruled. Nothing is created: when the full path ("Capacitors / Ceramic") does not exist the root ("Capacitors") is used, and when even that is absent the part stays uncategorized and the path comes back as `category_suggestion`. `category_suggestion` is `null` whenever the part was filed or the taxonomy said nothing we recognise.
- Provider assets (`image_url`, `datasheet_url`) are downloaded locally via `fetch_provider_asset` on the primary path only; failure leaves the upstream URL.
- Audit: one `part.specs_reconciled` row per refresh, carrying counts and key **names** only.
- Source: `backend/app/api/routes/parts_refresh.py`, `backend/app/domain/parts/services/spec_reconcile.py`.

### `DELETE /api/parts/{part_id}/provider-links/{provider}`

Unlink a **secondary** provider from a part. Drops its `part_provider_links` row, deletes the `source='provider'` fields it wrote, and demotes its `override` rows to plain `manual` (the user edited those, so they survive as their own).

"Wrote" is `custom_fields.provider` for a canonical key, and the `"{provider}:"` namespace for every other key (`provider_fields.py::provider_wrote_custom_field_row`). Both halves matter: a secondary also writes un-namespaced canonical keys, and a BARE `image_url` stamped with this provider's name belongs to whoever is primary now, so unlinking a demoted primary must not take it. An unstamped canonical row stays too — "nobody recorded who wrote this" is not evidence that this provider did.

**Response** — `200 OK`

```json
{ "data": {
    "provider": "mouser",
    "removed_fields": 5,
    "provider_links": [ { "provider": "digikey", … } ]
}, "status": { … } }
```

**Errors**

- `400` `part.provider_link_is_primary` — the named provider is the workspace's `parts_provider`. Use `PATCH /api/parts/{id}` with `unlink_provider=true`, which also releases the part columns. The guard reads `ws.parts_provider`, not the part's sticky `linked_provider`, so a link stays removable after an admin switches the workspace primary away from it (ADR-0031).
- `404` `part.provider_link_not_found` — no live link for that provider (also the cross-workspace answer).

**Notes**

- Rate limit: `60/minute` per workspace. Member+ (router gate).
- Audit: `part.provider_unlinked`, comment `provider=<name>`.
- No row another provider stamped is touched, and no unstamped row outside the `"{provider}:"` namespace.
- Source: `backend/app/api/routes/parts_refresh.py`.

## Provider lookup

### `POST /api/parts/lookup-mpn`

Cached MPN lookup against the workspace's provider. Used by the Add-Part wizard.

**Request** — `LookupIn`

| Field | Type | Required |
|---|---|---|
| `mpn` | string | yes |

**Response** — `200 OK`

```json
{ "data": { "found": bool, "result": { … } | null, "message": "…", "provider": "mouser" }, "status": { … } }
```

When no provider is configured the response is `{ found: false, result: null, message: "no provider configured (set one in Workspace settings)", provider: ws.parts_provider or "none" }` — i.e. a `200`, not an error (`parts_provider.py:28-34`).

**Notes**

- Rate limit: `60/minute` per workspace (`parts_provider.py:19`).
- Uses `lookup_with_cache` (`parts_provider.py:35`).
- Source: `backend/app/api/routes/parts_provider.py`.

## Scan import

### `POST /api/parts/bulk-import-from-scan`

Materialise a batch of scanned bag rows into Parts (and optional initial stock).

**Request** — `ScanImportIn`

| Field | Type | Required | Notes |
|---|---|---|---|
| `rows` | `ScanImportRow[]` | yes | Capped at 50 by Pydantic (`parts_scan.py:112`). |
| `idempotency_key` | string | no | When set, identical resubmits return the cached envelope (`parts_scan.py:129-156`). When absent, a SHA-256 content hash of all rows is used internally — but no cache HIT path runs without an explicit key, to preserve the duplicate-detection flow on a second scan of the same MPN (`parts_scan.py:144-156`). |

`ScanImportRow` fields: `mpn`, `quantity`, `storage_location_id`, `bag_signature`, `raw_bag_code`, `lot_name`, `lot_serial`, `comments`. TODO(verify): exhaustive list and which are optional.

**Response** — `200 OK`

```json
{ "data": {
    "rows": [ { "mpn": "…", "status": "created" | "duplicate" | "bag_rescan" | "bag_signature_mismatch" | "lookup_failed" | "invalid" | "row_failed" | "deadline_exceeded", … } ],
    "summary": { "created": N, "duplicate": N, "bag_rescan": N, "bag_signature_mismatch": N, "lookup_failed": N, "invalid": N, "row_failed": N, "deadline_exceeded": N },
    "provider": "mouser"
}, "status": { … } }
```

Per-row extras:
- `created` → `part_id`, `quantity_added`, `stock_error?`, `category_suggestion` (the category path the provider named when this workspace has nowhere to file the part; `null` when it was filed).
- `duplicate` → `part_id` of the existing live part (`parts_scan.py:275-281`).
- `bag_rescan` → `part_id`, `lot_id`, `storage_location_id`, `quantity` from the prior entry (`parts_scan.py:253-264`).
- `lookup_failed`, `invalid`, `row_failed`, `deadline_exceeded`, `bag_signature_mismatch` → `error: string`.

**Errors**

- `400` — workspace has no provider configured (`parts_scan.py:166-170`).

**Notes**

- Rate limit: `5/minute` per workspace (`parts_scan.py:80`).
- Per-row writes are wrapped in SAVEPOINTs (`db.begin_nested`) so a single row failure doesn't roll back the batch (`parts_scan.py:343-365`). `db.commit()` is called explicitly before returning (`parts_scan.py:429`); see the in-source comment for the partial-commit hardening (`parts_scan.py:404-417`).
- Per-row provider lookup runs in a function-scope `ThreadPoolExecutor(max_workers=2)` with an 8 s per-row timeout and a 60 s wall-clock budget (`parts_scan.py:57-60`, `parts_scan.py:175-189`, `parts_scan.py:298-314`).
- Idempotency cache row uses `INSERT … ON CONFLICT DO NOTHING` to avoid unwinding the outer tx on race (`parts_scan.py:418-427`).
- Source: `backend/app/api/routes/parts_scan.py:79-430`.

### `POST /api/parts/{part_id}/quick-remove-bag`

Consume from a previously-imported bag from the scan-import re-scan UI.

**Request** — `QuickRemoveBagIn`

| Field | Type | Required |
|---|---|---|
| `quantity` | int | yes |
| `storage_location_id` | UUID | TODO(verify) |
| `lot_id` | UUID | TODO(verify) |
| `comments` | string | no |

**Response** — `200 OK`, `data: null`, `message: "removed"`.

**Errors**

- `400` — `StockError` from `remove_stock`, e.g. over-quantity request (`parts_scan.py:593-594`).

**Notes**

- Delegates to `domain/stock/service.py::remove_stock` (`parts_scan.py:578-592`).
- Source: `backend/app/api/routes/parts_scan.py:563-595`.

## TODOs

- TODO(verify): `_DEFAULT_LIMIT` / `_MAX_LIMIT` exact values for the activity endpoint (defined in `_activity.py`).
- TODO(verify): exhaustive `ScanImportRow` field list and per-field optionality (defined in `domain/parts/schemas.py`).
- TODO(verify): `QuickRemoveBagIn` field optionality (defined in `domain/parts/schemas.py`).
