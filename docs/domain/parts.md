# Parts

Audience: engineer

The `parts` table is the catalogue: one row per distinct component the workspace tracks. This page covers `part_type`, the naming convention, MPN uniqueness, the linked-provider lifecycle, and the archive contract.

For the model definition see [`data-model.md`](data-model.md#parts). For the MPN uniqueness rationale see [ADR-0004](../adr/0004-mpn-uniqueness-per-workspace.md).

## `part_type`

`Part.part_type: String(20)` (`backend/app/domain/parts/models.py:66-67`). Default `"local"`. Four values:

| Value | Meaning | Stock semantics |
|---|---|---|
| `local` | No upstream provider linkage. | Stock writes go straight to the part. |
| `linked` | A distributor sells it: the primary provider owns the canonical fields (`linked_provider`, `linked_external_id`, `last_refresh_at`, `description_locally_edited` populated), or only a secondary knows it (an active `part_provider_links` row, `linked_provider` null). | Same as `local` — the linkage is metadata for refresh/asset fetch, not a stock dimension. |
| `meta` | Aggregator: a "type-of" container whose members are real parts. Built from `part_meta_members`. | Holds **no** on-hand stock itself. BOM consumption against a meta-part picks from any registered member (`backend/app/domain/builds/service.py:46-56`). |
| `sub_assembly` | Output of a build. Created automatically when a project's `associated_subassembly_part_id` is set; the `build_produce` row stocks it. | Treated as a regular part for stock-read purposes. |

The vocabulary is enforced only at the call site (the create-part schema). There is no DB CHECK constraint.

`local` and `linked` are **derived**, not user-owned: a part is `linked` when any provider knows it — `linked_provider` (the primary) or an active `part_provider_links` row (a secondary). `sync_part_type_and_log` (`backend/app/domain/parts/part_type.py`) re-syncs it at every link transition: both tiers of `refresh_part`, the unlink PATCH (dropping the primary keeps a part a secondary still sells `linked`), and `DELETE /api/parts/{id}/provider-links/{provider}` (dropping the only link makes it `local`). A secondary link sets the TYPE only; it still writes no identity column (ADR-0031). Each transition writes one `part.type_synced` audit row commented `part_type: local→linked` — a separate action from `part.updated` so the unlink PATCH, which writes both, never puts two rows under one action. `meta` and `sub_assembly` are user-declared roles and are never rewritten by a link event, even on a part that carries `linked_provider`. Alembic `0080` backfilled the 160 prod rows that drifted before this existed. Create derives it too: both create doors (REST `POST /api/parts`, MCP `create_part`) go through `domain/parts/services/create_part.py`, which re-reads the links after link-on-create ran, so a `linked` request with no MPN or no provider configured is stored `local` (#924). That create-time reading writes no `part.type_synced` row — there is no prior value, and `part.created` is the request's row; `meta` and `sub_assembly` are stored as declared.

## Naming convention

`parts.name` is the part's **canonical identity**, never project prose. `backend/app/domain/parts/naming.py` is the only definition of that rule; everything else calls it.

| Case | Name | Example |
|---|---|---|
| The part's category (or its nearest ancestor) has a `value_template` | The category's `refdes_prefix`, then the rendered template | `R 10 kΩ 1% 0603`, `C 1 µF 50 V X7R 0805`, `L 22 µH 5.3 A 1210` |
| Everything else | The MPN | `STM32F103C8T6` |
| A template that is exactly `{mpn}` | The MPN, with no class letter | `STM32F103C8T6`, not `U STM32F103C8T6` |

The manufacturer stays in `manufacturer` and the provider's copy stays in `description`. A project's words for a BOM line ("1k 1% 0402 - TL431 ref feed R") belong to `ProjectEntry.name`, which already carries the BOM's own "part" column verbatim.

Both inputs inherit up the category tree: a `value_template` and a `refdes_prefix` set on *Capacitors* cover *Capacitors / Ceramic* without being repeated. The template walk is `domain/eda/kicad_specs.py::rules_by_category`, shared with the KiCad library so the two surfaces cannot drift; the prefix walk is `naming.py::_refdes_prefixes` and follows the same archived-ancestor rule.

`canonical_name` returns `None` unless **every** placeholder in the template resolves. `domain/eda/value_template.py::render_value` is deliberately forgiving — it drops a missing spec so a KiCad `Value` still reads well on a half-specified part — and a name cannot afford that: `{resistance} {tolerance} {package}` on a part carrying only `package` renders `0603`, and a workspace of half-specified passives would all end up named `R 0603`. Callers fall back to the MPN instead. This is the normal state of a catalogue that has not been through spec normalisation, not a degraded one.

**Where it is applied.** At creation only, never on a read path:

| Door | Rule |
|---|---|
| `services/provider_import.py::create_from_provider_lookup` | Name defaults to the MPN, never the description. Upgraded to the canonical name at the end of the function, after `apply_provider_category` has filed the part and `reconcile_provider_specs` has written its canonical keys — before either of those the template has nothing to read, so the order is load-bearing. |
| `services/create_part.py::create_part` | A blank name defaults to the MPN. In a parametric category the supplied name is replaced, after linking, by the canonical name or the MPN (`name_generated: true`); elsewhere a name with a project role is refused. See [No project roles in names](#no-project-roles-in-names). |
| `projects/bom_import.py::_auto_create_values` | The MPN wins the name. The BOM's "part" column is the name only when the row has no MPN. |

**Names are not unique.** `parts.name` carries `ix_parts_ws_name` and a trigram index for search (`domain/parts/models.py`), but **no UNIQUE constraint** — `uq_parts_ws_mpn` is the identity constraint — and every consumer keys on the part id, KiCad included (`domain/eda/kicad_refs.py`). Two parts arriving at the same canonical name is a catalogue duplicate to resolve, not an error the convention prevents.

### No project roles in names

A library part is reused across projects, so its name describes the part, never its job on one board. Prod had 53 parts like `1M 1% - Return-node bias and servo sense`. The role belongs on the project BOM line (designator, comment, notes).

`backend/app/domain/parts/name_roles.py::detect_role` is the one detector, shared by the write paths and `part-rename --strip-role`; `backend/tests/test_name_roles.py` is its table of good and bad names. It answers `clean`, `role` or `review`:

| Rule | Role when | Review when |
|---|---|---|
| `separator` | `<head> - <text>` (hyphen, en or em dash, spaced) and the head is the MPN or a spec run (`1M 1%`) | the head is anything else (`Header - main board`) |
| `net_name` | a net label: `VCC_3V3`, `/RESET`, `Net-(…)` | a rail: `+5V` |
| `designator` | `R12`, `C3`, `U1`, `TP4` after the first token; dielectrics (`C0G`, `X7R`) excluded | three digits (`D882` is a transistor) |
| `for_project` | `… for <x>` behind the MPN or a spec run | behind anything else (`Bracket for enclosure`) |
| `text_after_specs` | a spec run followed by a role word (`decoupling`, `pull-up`, `feedback`, …) | followed by any other non-generic word |
| `role_word` | the MPN followed by an unambiguous role word (`bypass`, `pull-up`) | — |

A dash with no spaces never splits, so hyphenated MPNs (`RC0603FR-0710KL`) are clean, and so is an MPN plus a generic function (`TPS61022RWUR boost converter`). A tail made only of specs and generic words (`USB-C receptacle - 16 pin`) is not a role.

**Enforcement** (`backend/app/domain/parts/services/part_name_policy.py`), on REST `POST /api/parts`, `PATCH /api/parts/{id}`, MCP `create_part`, and reported by both `validate_part` doors:

- **Parametric category** — the nearest `value_template` names a spec, not just `{mpn}`. A supplied name is ignored: the part is named by `canonical_name`, or by its MPN until its specs can render the template. The response carries `name_generated: true`. Without an MPN and without renderable specs the supplied name stands and is checked like any other.
- **Everywhere else** — a `role` verdict is `422 part.name_has_role` with `role`, `rule`, `suggested_name` (the MPN plus the generic function the name had) and a `hint` pointing at the BOM line. A `review` verdict is accepted.
- **Only a changed name is checked** on PATCH, so a part named by role before the rule stays editable.

### `part-rename`

The `run_job part-rename` sweep brings an existing catalogue up to the convention (`backend/app/domain/parts/services/part_rename.py`). One of the four operator-run jobs: dry by default, `--apply` to write (refused without `--report`, since it rewrites `parts.name` in place), `--workspace` to scope, and `--include-free` to widen what it touches. `part_eda.value` overrides are untouched. See [ADR-0021](../adr/0021-periodic-jobs-scheduler.md) for the job registry and [deployment](../deployment.md#operator-run-jobs) for the procedure.

Every active part classifies as one of:

| Class | Name is | Renamed by default | Old name kept in |
|---|---|---|---|
| `canonical` | already what the convention wants | no rename needed | — |
| `mpn` | the MPN | yes, when a template gives it a canonical name | `mpn` column |
| `description` | the provider's `description` | yes | `alias` |
| `role_suffix` | `<canonical or mpn> - <role>` | yes | `alias` (the role only; the head is the new name) |
| `free` | anything else — hand-typed | **no**, unless `--include-free` | `alias` |

Two rules keep the sweep from destroying text:

- **`free` names are left alone** unless `--include-free` is passed. It is the one class the import never produced, so the name is somebody's deliberate choice. They are still listed in the report, with `skip_reason=free_excluded`, so the decision is made from data.
- **A part that already has an `alias` is skipped**, not renamed, because `uq_cf_unique` allows one row per key and the old text would have nowhere to go. The exception is the `description` class, which is renamed anyway and reported as `old_name_preserved_in=description` — weaker than an alias, since a provider refresh can rewrite that column, but not nothing. Both cases count as `skipped_alias_conflict`.

**`--strip-role`** runs a different sweep (`backend/app/domain/parts/services/part_role_strip.py`) over the same parts, using the detector above. A `role` name is renamed to the canonical name when the template renders, else to the MPN plus the generic function the name had (`AMS1117-3.3 LDO for servo board` → `AMS1117-3.3 LDO`). The full old name becomes the `alias` custom field, which the part searches (REST list `q`, `GET /api/search`, MCP `search_parts`) also match, and the role text is appended once to `notes_markdown` as `named by role: <role>`. A `review` name is listed and never renamed. A part with no MPN and no rendered name (`no_target`), or whose `alias` is taken (`alias_exists`), is skipped. Its CSV is `workspace_id, part_id, mpn, old_name, new_name, detected_role, rule, action, reason`, with `action` one of `rename`, `review`, `skip`. It cannot be combined with `--include-free`. The audit row is the same `part.bulk_renamed`, commented `mode=strip_role` with counts.

The CSV carries `workspace_id, part_id, mpn, old_name, new_name, class, alias_written, old_name_preserved_in, skip_reason`, streamed to `--report` or to stdout. `old_name` and `alias_written` are written verbatim; every other column is prefixed with an apostrophe when it starts with a spreadsheet formula character, so the recovery copy is never corrupted by the mitigation. The file's mode and the readable error for an unwritable path belong to `cli/run_job.py::_report_stream`, shared by every operator-run job.

## MPN uniqueness

The load-bearing rule. Partial unique index `uq_parts_ws_mpn` on `(workspace_id, mpn)` with predicate `mpn IS NOT NULL AND archived_at IS NULL` (`backend/app/domain/parts/models.py:33-39`, alembic 0011).

Implications:

- Two active parts in the same workspace cannot share an MPN.
- `mpn IS NULL` is allowed any number of times — manual / sub-assembly parts often have no MPN.
- **Archiving frees the MPN.** An archived part is excluded from the index, so a replacement can claim the same MPN. This is intentional — archive is the unmake operation. See [ADR-0004](../adr/0004-mpn-uniqueness-per-workspace.md).
- Two workspaces can have the same MPN — the index is `(workspace_id, mpn)`.

The create-part route returns `409 Conflict` with `{ existing_id, existing_name }` on collision (`CLAUDE.md` — "Hard invariants").

## Indexes

`Part.__table_args__` (`backend/app/domain/parts/models.py:27-57`):

- `ix_parts_ws_name` — sort/filter listings.
- `uq_parts_ws_mpn` — partial unique, predicate above.
- `ix_parts_ws_ipn` — internal part number lookup.
- `ix_parts_ws_archived` — universal active-row filter.
- `ix_parts_ws_name_trgm`, `ix_parts_ws_mpn_trgm` — pg_trgm GIN for ILIKE search (alembic 0018, BE2-018). Single-column GIN; the planner bitmap-ANDs with the (workspace_id, archived_at) btree.

## Provider linkage (`linked` parts)

Three fields cooperate (`backend/app/domain/parts/models.py:78-88`):

| Field | Role |
|---|---|
| `linked_provider` | Which provider owns the canonical fields (`mouser` / `digikey`). |
| `linked_external_id` | Upstream identifier (e.g. Mouser's `ManufacturerPartNumber` after lookup). |
| `last_refresh_at` | Updated on every successful provider fetch. |
| `description_locally_edited` | Flips to `True` when a user edits the description on a linked part, so subsequent refreshes don't overwrite it. |

The provider lookup pipeline lives in `backend/app/domain/parts/providers/`; see [providers](providers.md).

### Refreshing a part, one at a time or a catalogue at a time

One (part, provider) refresh is one function,
`domain/parts/services/provider_refresh.py::refresh_part`: resolve the client,
look up the MPN, drive the part columns on the primary tier, file the category,
reconcile the specs, upsert the link. `POST /api/parts/{id}/refresh-from-provider`
calls it once and keeps only its HTTP concerns; the `provider-refresh` operator
job calls it for every active, linked part with an MPN in a workspace. Sharing
the function is the point — the rules about which tier owns which column and
whose namespace a key sits in are decided once, in one place.

The job exists because the catalogue was imported before the importer knew what
it knows now. It is `--dry-run` by default, throttled between provider calls,
commits per batch so a run cut short keeps what it finished, and stops at exit 3
when a provider reports it is out of quota. Two rules make it safe to run
unattended: every pair needs an EXACT MPN match, because DigiKey falls back to a
fuzzy keyword search and a near miss would write another product's specs onto
the part and re-file it under that product's taxonomy; and
`--link-missing-providers` adds SECONDARIES only, because promoting a provider
to a part's primary rewrites six columns from a provider nobody chose for that
part and is a per-part human decision. See
[the runbook](../runbooks/provider-refresh.md).

`--include-unlinked` widens the SCOPE rather than what a part is asked, to the
parts no provider has ever been linked to — typed in, or imported from a BOM.
Each is asked of the primary first and then of every secondary with
credentials, and it is the one case where the primary may claim a part it has
never owned: a part with no link row and no `linked_provider` has no primary to
displace and no provider-written column to overwrite. The claim writes the
linkage columns and the derived `part_type`, fills a NULL `category_id`, and
writes the canonical specs and assets like any primary refresh — but
`manufacturer`, `footprint` and `description` are filled only where the part is
silent, meaning the column is empty or holds nothing but the part's own MPN (a
scan-created part carries its MPN as its description). A description somebody
typed survives, and so does one flagged `description_locally_edited`. That is
the difference between claiming an unowned part and refreshing an owned one,
where the vendor is the source of record for those columns.

The primary is offered an unlinked part exactly once, which follows from the
scope rule rather than being a separate decision: once any provider has linked
the part it is no longer unlinked, so a primary that missed while a secondary
hit never gets a second pass. Promoting it afterwards is the per-part human
action it always was — `POST /api/parts/{id}/refresh-from-provider`. The
runbook says which CSV line to watch for.

## Specs and category on a provider payload

A provider lookup result becomes `custom_fields` rows through exactly one
writer, `backend/app/domain/parts/services/spec_reconcile.py`, used by the
create path (`services/provider_import.py`) and the refresh route
(`api/routes/parts_refresh.py`) alike. Before that there were two copies of
"write the specs" and neither normalised anything, which is why prod carries
9,377 provider rows including 277 ECCN codes and about a thousand whose value
is literally `-`.

`spec_schema.normalise` sorts every upstream key into one of four buckets:

| Bucket | Key written | Notes |
|---|---|---|
| canonical | the schema key (`resistance`) | Un-namespaced from BOTH tiers, parsed into a display string plus a `value_num` sidecar, and stamped with `custom_fields.provider`. |
| catalog | the upstream key, namespaced per ADR-0031 | Price / stock / packaging. Unchanged by A3 — `web/src/lib/providerCatalog.ts` keys off these exact names. |
| optional | the upstream key, namespaced per ADR-0031 | Anything else parametric, kept verbatim, so ICs and connectors lose nothing. |
| dropped | nothing | Customs codes, `-` values, and aliases a higher-precedence alias already answered. |

### The common keys

Ten keys are merged into every category, including one the schema does not
model. `package` is the only mandatory one — a resistor with no published
height is not an incomplete resistor.

| Key | Unit | From |
|---|---|---|
| `package` | — | `Package / Case`, `Supplier Device Package` |
| `mounting` | — | `Mounting Type` |
| `operating_temp` | °C | `Operating Temperature` |
| `height` | m | `Height - Seated (Max)`, `Height (Max)` |
| `length` | m | `Size / Dimension` (first dimension), Mouser `Length` |
| `width` | m | `Size / Dimension` (last dimension), Mouser `Width` |
| `pin_count` | — | `Number of Pins` |
| `pin_pitch` | m | `Pitch`, `Lead Spacing` |
| `automotive` | — | `Ratings` / `Qualification`, AEC-Q token only |
| `device_marking` | — | `Part Marking`, `Marking` |

Three of them take *part* of a value, through a transform named on the
`SpecKey` and defined in `parts/spec_extract.py`:

- **`Size / Dimension` feeds two keys.** `0.126" L x 0.063" W (3.20mm x
  1.60mm)` is a length AND a width. It is the only one-to-many alias in the
  schema; everywhere else, one upstream name feeding two canonical keys is
  a bug, because the winner would depend on tuple order.
- **Dimensions prefer the vendor's metric equivalent.** `parse_si` has no
  inch entry and is not getting one — a unit conversion is a different
  thing from an SI prefix — so `0.087" (2.20mm)` is read as 2.2 mm.
- **`Ratings` yields the AEC-Q token or nothing.** The key was on the junk
  denylist because most of what it carries is prose. A value with no
  AEC-Q in it is *dropped*, not kept verbatim: the transform returning
  `None` is what keeps the prose off the Specs tab.

A category may answer a common key with one of its own — a connector's
`pitch` is the common `pin_pitch` under the same upstream name — in which
case the common key is dropped for that category, so one value writes one
row. The override takes the dropped key's aliases with it, so a
connector's `Lead Spacing` still lands somewhere.

Two rules follow from canonical keys being shared:

- **Precedence, not recency, decides a contested key.** `digikey` >
  `mouser` > an unranked adapter; a NULL `provider` is unclaimed.
  DigiKey's `Parameters[]` is a real attribute table, while Mouser's
  value for the same key is mined out of prose by nine regexes in
  `providers/mouser.py`.
- **Ownership for the delete pass is per row, not per key prefix.**
  `provider_fields.py::provider_wrote_custom_field_row` reads
  `custom_fields.provider` for a canonical key — strictly, so an unstamped
  row is nobody's — and falls back to the ADR-0031 namespace rule for
  everything else, so unlinking a demoted primary cannot take the part's
  bare `image_url` with it. Writing is looser: `provider_outranks` treats
  an unstamped row, and an archived one, as claimable.

Junk rows already on a part are **archived** rather than deleted, and the
read paths (`GET /api/custom-fields/by-object/...`, the MCP part-detail tool)
filter `archived_at IS NULL`. A stale-but-real row keeps the hard delete it
has always had.

### The categories the schema models

Twenty slugs: the passive and discrete classes (`resistor`, four
capacitor dielectrics, `inductor`, four diode types, `led`, two transistor
types) and seven active-component classes — `ic`, `connector`, `crystal`,
`fuse`, `switch`, `transformer`, `mechanical`. Before the second group
existed, every value on an IC or a connector was kept verbatim under
`optional`, so nothing sorted and no key could be reported missing.

`crystal` covers crystals, oscillators and resonators together, because no
vendor taxonomy separates them reliably and the keys overlap. `frequency`
is its only mandatory key, and it is the one all three have:
`load_capacitance` belongs to a crystal alone, so requiring it would flag
every oscillator in the workspace forever — noise, not a finding. It is
still on the class's `value_template`, where an absent key renders nothing.

`parts.category_id` is filled on the same pass when it is NULL, from the
provider's own taxonomy (`spec_schema.category_for_provider` →
`categories/service.py::resolve_category_path_or_root`). Nothing is created:
an unresolvable path comes back as `category_suggestion` on the response. A
category the user picked is never overruled — which is also why the part
keeps its own category's spec schema.

See [ADR-0034](../adr/0034-spec-schema.md) and
[ADR-0031](../adr/0031-primary-and-secondary-parts-providers.md).

## Default storage

Two columns govern where stock for a part lands by default:

- `default_storage_location_id` (`backend/app/domain/parts/models.py:72-74`) — FK to `storage_locations`, `ON DELETE SET NULL`. **DB-enforced workspace check** via `parts_default_storage_workspace_check` trigger (alembic 0036) — see [workspace-isolation](workspace-isolation.md).
- `default_storage_mandatory: Boolean` (`backend/app/domain/parts/models.py:75`) — when true, `add_stock` rejects any write whose storage either omits or differs from `default_storage_location_id` (`backend/app/domain/stock/service.py:418-426`).

The mandatory check covers the omitted-storage case explicitly — earlier the chain short-circuited when `storage` was None and any row that simply omitted `storage_location_id` would land with NULL even on a mandatory-default part. The bulk-import-from-scan flow exploited this implicitly. Fixed in BE CRIT-2.

## Serialization

`serialized: Boolean` (`backend/app/domain/parts/models.py:76`). When the workspace has `serial_tracking_enabled` AND the part is `serialized`, every stock-add must produce exactly one serialised lot (quantity=1, `lot.serial_number` required). Enforced in `add_stock` (`backend/app/domain/stock/service.py:431-436`) and `orders.receive` (`backend/app/domain/orders/service.py:106-114`).

See [lots-and-serials](lots-and-serials.md).

## Archive contract

`archived_at: DateTime` (inherited from `WorkspaceOwned`). Soft-archive is the universal delete pattern.

- The route is `POST /api/parts/{id}/archive` (`backend/app/api/routes/parts_core.py:297`).
- Read endpoints can opt in with `?archived=true` (`backend/app/api/routes/parts_core.py:60`).
- The "load even if archived" path uses `_get_part(..., include_archived=True)` so the archived part page still loads — but write endpoints reject archived parts (`backend/app/api/routes/parts_core.py:212-223`).
- Bulk archive via `POST /api/parts/bulk-archive` returns `{ archived_ids, already_archived_ids, not_found_ids }` (`backend/app/api/routes/parts_core.py:379-440`).
- Archiving frees the MPN for re-use (the partial unique excludes `archived_at IS NOT NULL` rows).

Hard-delete is not exposed; FKs use `SET NULL` so a hypothetical hard-delete would leave the audit trail intact.

## Adjacent tables

`part_cad_keys` (`backend/app/domain/parts/models.py:91`) — secondary CAD-footprint identifiers per part. `source` distinguishes manual vs imported. The table carries `workspace_id` for direct isolation filtering, and migration `0054` adds a trigger so `workspace_id` must match the owning `part_id`. CASCADE on `workspace_id` and `part_id`. See [workspace-isolation](workspace-isolation.md).

`part_meta_members` (`backend/app/domain/parts/models.py:100`) — a meta-part's registered concrete members. Composite unique `(meta_part_id, part_id)`. CASCADE on either side. See [builds-and-bom](builds-and-bom.md) for how members are used during consume.

`part_substitutes` (`backend/app/domain/parts/models.py:111`) — registered substitute relationships between regular parts. `direction` is `bidirectional` (default) or one-way. CASCADE on either side. The build-consume path expands the candidate set via `_candidate_part_ids` (`backend/app/domain/builds/service.py:46-74`).

`bulk_import_idempotency` lives in this module too — covered in [scan-import](scan-import.md).

## Service entry points

There is no dedicated `parts/service.py`. Logic for parts splits across the route module and the helpers under `backend/app/domain/parts/services/`:

| Operation | Entry point | Notes |
|---|---|---|
| Compute bag signature | `domain/parts/services/bag_signature.py::compute_bag_signature` | Server-side mirror of TS `bagSignature`; see [scan-import](scan-import.md). |
| Provider MPN lookup with cache | `domain/parts/services/provider_cache.py::lookup_with_cache` | TTL cache + per-provider circuit breaker. |
| Force-fresh provider lookup | `domain/parts/services/provider_cache.py::lookup_fresh` | Skips cache read; still applies circuit breaker. |
| Download provider asset | `domain/parts/services/assets.py::fetch_provider_asset` | SSRF-hardened download to UPLOAD_DIR. |
| Create a linked part from a lookup | `domain/parts/services/provider_import.py::create_from_provider_lookup` | Returns `ProviderImportOutcome(part, report, category_suggestion)`. |
| Write a provider payload onto a part | `domain/parts/services/spec_reconcile.py::reconcile_provider_specs` | The single writer for create AND refresh. |
| Refresh one part from one provider | `domain/parts/services/provider_refresh.py::refresh_part` | Shared by the refresh route and the `provider-refresh` job. |
| Sweep a workspace's linked parts | `domain/parts/services/provider_refresh_job.py::refresh_linked_parts` | Operator-run; throttled, quota-aware, commits per batch. |
| File an uncategorized part | `domain/parts/services/spec_reconcile.py::apply_provider_category` | Never overrules a category the user chose; creates nothing. |
| Build a configured provider | `domain/parts/providers/base.py::make_provider` | Factory keyed on `workspaces.parts_provider`. |
| Archive / restore / bulk-archive | `api/routes/parts_core.py::archive_part`, `unarchive_part`, `bulk_archive_parts` | Inline; no dedicated service. |
