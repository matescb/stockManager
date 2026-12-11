# Changelog

Through Phase 10, each phase corresponded to a single squashed commit +
a `docs/phases/NN-*.md` document. The post-Phase-10 stream below didn't
follow that model — it's a continuous flow of product work + production
hardening landing per-commit. Themes are summarised below; `git log` is
the canonical record.

## Breaking changes

- **AUD-121 / #812** `audit_log.comment` throttle rows changed from the
  legacy `throttled` literal to `throttled:rate` for rate-limit throttles
  and `throttled:concurrent` for concurrent-request throttles. Downstream
  consumers filtering audit logs by the old value must update their filters.

## Unreleased

- **Unit secrets need a dedicated token scope; `sm-unit` hardening.** `api_tokens.scope` gains `secrets` (alembic 0103): the only token scope that may fetch unit-secret ciphertext or store a secret, limited to the routes `sm-unit` uses. A `full` token gets `403 auth.token_scope` on those routes; a browser session is unaffected. `sm-unit` now escapes control characters in everything it prints (a server-supplied name cannot repaint the terminal or forge a row), refuses a recipient that is not a plain `age1…` string or that names an age plugin other than `yubikey` (extend with `SM_UNIT_AGE_PLUGINS`), and writes the trusted-recipient file one checked key per line. The ABCL CSV uses the shared `core/csv_safety.py` guard.
- **Pre-printed blank stickers, end to end.** Settings -> Blank stickers (also linked from the label designer) prints a batch of 25x25 bag stickers or 10x5 board labels six across (`POST /api/codes/blank` with `print: true`; the label kind picks `Bag sticker 25x25` or `Board label 10x5, 6 across`, seeded on first use), lists batches with printed / assigned counts (`GET /api/codes/blank/batches`), re-prints a batch or only its unused stickers (`POST /api/codes/blank/{batch_id}/print`), switches the loaded roll and shows queued rows "waiting for media", and queues the DataMatrix sample row. Opening a blank sticker's QR (`/c/{code}`) shows "Assign this sticker": part, quantity and box make one lot bound to the sticker; a board sticker waits for the units feature. Box intake takes a sticker (QR URL by camera or USB scanner, or the bare code) in place of a distributor label and asks for the part and the count. User guide: `docs/user/pre-printed-stickers.md`.
- **Blank object codes for pre-printed stickers (migration 0097).** `POST /api/codes/blank {count, label_kind}` mints up to 600 codes that name nothing yet, as one batch (`GET /api/codes/blank?batch_id=&state=` lists them); `POST /api/codes/{code}/assign` binds one to an object, once (409 `code.already_assigned` / `code.entity_has_code` with `existing_code`). `GET /api/codes/{code}` answers a blank code with `state: "unassigned"`. Box intake accepts a scanned blank sticker (`code`, bare or its `/c/` URL) as the identity of a bag with no distributor code: part + count make one lot bound to the sticker, and re-scanning it finds that bag.
- **Multi-across label rolls, the loaded-media guard, and two roll templates (migration 0098).** Label templates gain `columns`, `column_pitch_mm` and `edge_margin_mm`; a row of a six-across roll prints as one wide label, each column with its own code. New `datamatrix` element (bare `{{code}}` by default; a pinned size too small for the code is refused before it reaches the printer). `POST /api/label-templates/defaults` also seeds `Bag sticker 25x25` (QR of the URL) and `Board label 10x5, 6 across` (14x14 DataMatrix). `/api/printing`: `GET/PUT /media` records the roll in the printer — a job for another roll stays `queued` with `waiting for media 10x5x6` (test-print answers 202) and prints once the roll is switched; `POST /print-codes` queues a code list in rows; `POST /sample-sheet` queues one row of DataMatrix size variants for a scanner test. No media setting = prints as before. Printer bridge unit `deploy/systemd/stockmanager-printer-bridge.service` and runbook `docs/runbooks/label-printer.md`; printing stays disabled until `PRINT_HOST` is set.
- **Units: individually tracked boards, devices, modems and SIMs (migrations 0099 and 0100, ADR-0038).** New `/api/places` (customers, sites, repair) and `/api/units` with `/events`, `/move`, `/state`, `/install`, `/remove`, `/identifiers` and `/by-code/{code}`. A unit's serial is its object code (pre-printed label or minted). The append-only `unit_events` log is the truth; state, firmware, whereabouts and parent on `units` are its cache, written only by `record_event`. A unit taken from a lot writes one `unit_out` ledger row when it leaves the owner's stock (installed, at a place, scrapped) and one `unit_return` row when it comes back; units typed in by hand never touch the ledger.
- **Unit secrets: age ciphertext the server cannot read (migration 0101, ADR-0038).** `/api/secret-recipients` holds the workspace's YubiKey age public keys (owner/admin to add or archive, from a browser session; an API token gets 403). `POST /api/units/{id|by-code/{code}}/secrets` stores an ASCII-armoured age file (≤ 64 KiB) encrypted to at least two active recipients, checked against the file's age header (a `piv-p256` stanza with each claimed YubiKey's tag, an `X25519` stanza per native key, no passphrase); a new secret with the same unit, kind and label supersedes the old one, which is kept. `GET …/secrets` returns metadata only; `GET …/secrets/{sid}/ciphertext` (owner/admin) is the only response carrying ciphertext and writes a `unit_secret.fetched` audit row per fetch. The server holds no key and never decrypts. Web: Settings → Secret recipients (warns under two keys) and a `UnitSecretsPanel` showing the `sm-unit` command to decrypt.
- **Station tokens and bench events for units (migration 0103, ADR-0038).** `api_tokens.scope` (`full` default, `station`): a station token may only `GET /api/units/by-code/{code}` and `POST /api/units/by-code/{code}/events` / `/attachments`; every other route answers 403 `auth.token_scope` and `/mcp` refuses it. Bench events (`fw_flashed` with `tool` and `result`, `test_result` with `result`/`name`/`summary`/`attachment_id`, `state_changed`, `identifier_added`, `note`) need an `idempotency_key` and an `occurred_at` within 7 days back / 5 minutes ahead; a failed flash leaves the cached firmware alone. New MCP tools `get_unit`, `search_units`, `list_unit_events`, `record_unit_event`; no unit secrets through MCP.
- **As-built configuration list (ABCL) per unit, with frozen snapshots (migration 0102, ADR-0038).** `GET /api/units/{id}/abcl` (and `/by-code/{code}/abcl`) returns the unit and everything installed in it, recursively and in a fixed order: part, MPN, manufacturer, serial, hardware revision, firmware and image hash, identifiers, state, modifications and install date; `?format=csv|json` downloads it. `POST /api/units/{id}/abcl/snapshots` freezes it as version N (immutable `unit_abcl_snapshots`); `GET …/abcl/diff?from=N&to=M|live` lists added, removed and changed items and firmware changes. Moving a unit to a customer or site answers `abcl_snapshot_suggested`. Secrets show only as a count. MCP `get_unit_abcl`; web page `/units/{id}/abcl` prints like the build pick list.
- **Label boards: turn a lot into tracked units (ADR-0038 intake).** `POST /api/lots/{lot_id}/units` makes one unit per scanned pre-printed code from a received or built lot, with no ledger row; `GET /api/lots/{lot_id}/units` gives the running count. A lot cannot yield more units than its on-hand quantity minus its units still in stock (409 `unit.intake_exceeds_lot`; also enforced on `POST /api/units` with a `source_lot_id`). Re-posting the same codes is safe. A serialized part's lot gives its unit the lot serial as a `vendor_serial` identifier. Web: a **Label boards** dialog (USB reader, camera, typed) on the lot's new **Units** tab, offered after an order receive and on a build's output lot.
- **Units and places in the web app.** A **Units** sidebar entry lists tracked boards, devices, modules and SIMs (serial, part, kind, HW revision, state, firmware, whereabouts, parent device) with state / kind / part / place filters, identifier search, CSV export and open-by-code. The unit page has Overview (state, firmware, effective whereabouts through the parent chain, identifiers), Contents (install by scanned or typed code, remove), History (event log newest first; note, modification, state and move dialogs) and Secrets / ABCL tabs reserved for their panels. `/places` manages customers and sites as a tree and lists the units at each. `/c/<code>` opens a unit; unit label templates load in the designer. User help: "Track boards and devices one by one".
- **`sm-unit`, the owner's command-line tool for units (`tools/sm_unit/`).** `secret put/get/list`, `recipients` and `rewrap` encrypt unit secrets (MCU keys) locally with `age` to every registered YubiKey recipient (at least two) and upload only ciphertext, refusing any recipient missing from the machine's trusted list (`recipients --trust`, `$SM_UNIT_RECIPIENTS`); `secret get` decrypts with a YubiKey touch to stdout or a 0600 `-o` file. `fw`, `test`, `state` and `show` record firmware/test/state events over `POST /api/units/by-code/{code}/events`. Standard library only; runbook `docs/runbooks/unit-secrets.md`.
- **Units are labelled with pre-printed blank stickers (integration of the units and blank-sticker work).** A unit's explicit `code` (on `POST /api/units` and in lot intake `POST /api/lots/{lot_id}/units`) must be an unassigned blank code of this workspace and is ASSIGNED to the unit; any other code is refused (`422 unit.code_unknown`, or `409 unit.code_taken`). Opening a blank board sticker (`/c/{code}`) offers "A new board or device": pick the part and the lot it came from, and the sticker becomes the new unit's serial; a bag sticker keeps the bag flow, and either can switch. The `Board label 10x5, 6 across` roll template is now a unit template. The unit page's Secrets and ABCL tabs are the real panels. `sm-unit` now speaks the server's bench-event contract (required idempotency key, `state_changed` `{to}`, `test_result` `{result, name}` with `--report` uploaded as an attachment) and is pinned against the real routes by `backend/tests/test_sm_unit_contract.py`. The activity timeline names the `unit_out` / `unit_return` ledger rows.
- **Parametric CAD job reports are spreadsheet-safe, and a malformed footprint cannot stop a job.** The reports of `cad-wire`, `category-refine`, `symbol-collapse`, `footprint-collapse`, `footprint-dedupe` and `part-rename` (including `--strip-role`) go through one helper, `core/csv_safety.py`: a text cell that starts with `=`, `+`, `-`, `@`, tab or CR gets a leading apostrophe; plain numbers and the recovery column `old_name` are left as they are. A hosted footprint whose pad carries a non-finite number (`inf`, `nan`, `1e999`) now reads as unreadable (flagged, no signature) instead of raising inside a job that walks every workspace.
- **Parametric CAD rollout runbook and one pad reader (phases 2-5 integration).** `docs/runbooks/parametric-cad-rollout.md` runs the eight operator jobs in order (category-seed → cad-wire → category-refine → spec-normalize → symbol-collapse → footprint-collapse → footprint-dedupe → part-rename --strip-role), each dry run → CSV to the owner → `pg_dump` → `--apply`, with the rollback for each. `footprint-collapse` and the geometry signature behind `footprint-dedupe` now read pads through the one `pad_geometry.read_pads`. `symbol-collapse --apply` now requires `--report` (it can clear hand-uploaded symbols), `footprint-collapse`'s CSV adds `old_footprint_id`, and the parametric-CAD job specs live in `cli/run_job_operator.py::PARAMETRIC_CAD_JOBS`. No production data changes on deploy.
- **Heartbeat checks answer for every registered job (#932).** `--check-heartbeat` / `--check-all-heartbeats` no longer raise for a scheduled job with no interval setting (`sourcing-cache-sweep`, `sourcing-alerts-evaluate`, `print-dispatch`, `print-job-reconcile`); its heartbeat is judged by age alone.
- **A new part's `local` / `linked` type is derived at create (#924).** `POST /api/parts` and MCP `create_part` store `linked` only when the part came out of the create with a provider link; a `linked` request with no MPN or no provider configured is stored `local`. `meta` and `sub_assembly` are stored as declared.
- **Two operator jobs file parts into leaf categories and wire the canonical CAD library on the server (parametric CAD phase 2).** `category-refine` moves parts filed directly under a seed root (Capacitors, Diodes, Inductors, Transistors) into the leaf their stored description and specs name — Ceramic/Electrolytic/Tantalum/Film, Schottky/Zener/TVS/LED/Rectifier, Ferrite bead/Common-mode choke/Power, MOSFET N/P, BJT NPN/PNP — only when all evidence agrees; ambiguous parts stay and are listed, parts below the root are never touched, one audit row per move, `--apply` needs `--report`, and the CSV ends with the gap list of parametric-class parts with no `package` spec. `cad-wire` sets each wired category's `default_symbol_id` and package map from the canonical entry list (now in `backend/app/domain/categories/data/`, still read by `scripts/cad_canonical_seed.py`), filling only NULLs and missing rows; a canonical name held by a non-canonical entry is reported, and wired only with `--adopt-name-held`.
- **`symbol-collapse` collapses plain passive symbols onto a hosted category default (parametric CAD phase 3, item 8).** When a part's category resolves to a hosted default symbol, the part's own manual or vendor symbol is cleared if it has the same pins (numbers, names, types), or is a 2-pin `^(C|R|L|D|LED|FB)_` symbol with the default's pin numbers and names. Polarised and non-polarised symbols never mix. Parts the rules refuse are reported as `kept`. The new `--archive-orphans` flag archives, never deletes, non-canonical hosted symbols no part and no category references. The CSV gains `symbol_id` and `rule` columns.
- **New operator job `footprint-collapse` (parametric CAD phase 3).** Clears a part's own footprint where its `package` maps to a canonical footprint, so the category package map takes over. The CSV shows the old and new footprint and a pad-geometry diff; parts whose pads differ by more than `--tolerance-mm` (default 0.15), whose pad count differs, or whose geometry is unknown (external stock refs, unless `--trust-stock-names`) are flagged and left alone. Stale fitted 3D placements and pin/pad acceptances are listed. Dry run by default; `--apply` needs `--report`.
- **One hosted entry per land pattern (parametric CAD plan items 10 and 12).** `domain/eda/geometry_signature.py` gives every hosted footprint a pad signature (0.01 mm; pad order, origin and orientation normalised, chiral mirrors kept apart) and every symbol a pin signature (+ `Reference` prefix). New operator job `footprint-dedupe` (`--symbols` for symbols; dry run by default, CSV report) folds entries with the same signature, 3D model reference and class onto one keeper — `canonical` first, else the most used — repoints parts, package maps, category default symbols and footprint pin/pad acceptances, and archives the rest; a capacitor and a resistor footprint are never merged. Uploading a symbol or footprint that matches an active entry (`POST /api/eda/symbols` / `/footprints`, MCP `upload_eda_asset`) returns that entry with `found_existing: true` instead of a twin; a `canonical` upload only matches canonical entries.
- **Parametric categories keep their CAD clean (parametric CAD phase 4, items 11 and 13).** For a part whose category supplies a hosted symbol or maps its `package` to a footprint, the vendor-zip / LCSC imports and MCP `upload_eda_asset` with `part_id` store the vendor symbol (and the footprint, when the package maps) without attaching it and report `inherited` plus `symbol_source` / `footprint_source` (MCP also `symbol: "inherited"`); `PUT /api/parts/{id}/eda` and MCP `set_part_eda` refuse a new per-part symbol/footprint on such a slot with 422 `eda.override_reason_required` unless `override_reason` is given, audited as `part_eda.cad_override`. Such a part is complete only with the spec keys its Value template reads plus `package` — built-in `spec.<key>` items (`builtin:parametric_spec`, `when: "complete"`) on policy-status, validate and `create_part`'s `incomplete`. Non-parametric parts are unchanged.
- **Part names never carry a project role (parametric CAD phase 4b).** One detector (`domain/parts/name_roles.py`) spots `- decoupling`, `for <project>`, designators (`R12`), net names (`VCC_3V3`) and role words after the specs. In a category whose value template names a spec, `POST /api/parts`, `PATCH /api/parts/{id}` and MCP `create_part` ignore a supplied name and generate it (`name_generated: true`); elsewhere a role name is refused with 422 `part.name_has_role` and a `suggested_name`, and `validate_part` reports it. Only a changed name is checked. `part-rename --strip-role` renames existing role names to the template name or MPN, keeps the old name as an `alias` (now matched by part search) and the role in the notes; unsure names are listed as `review`.
- **Part rulebook, and where a part's CAD comes from in the UI (parametric CAD phase 5).** `docs/rulebook/adding-parts.md` is the one source for adding a part (leaf category, naming without project roles, when not to attach a symbol or footprint, SPICE, datasheets, refusal codes, editing a canonical footprint); the MCP server instructions carry its short form, and `docs/api/mcp.md`, `docs/README.md` and the assistant help page link it. The part CAD tab shows where KiCad gets the symbol and footprint (`Inherited from category: C (canonical)`, `From package 0402: …`), and **Settings → Categories → CAD** sets a category's hosted default symbol and edits its package → footprint map.
- **A part only a secondary provider sells reads `linked`, not `local`.** `part_type` now follows any active provider link, not only the primary's `linked_provider`, so a DigiKey-only part in a Mouser-primary workspace stops showing as a local part. Dropping a part's only link makes it `local` again. No identity column changes hands (ADR-0031).
- **Parts inherit their KiCad symbol and footprint from the category tree (parametric CAD phase 1, migrations 0092 and 0093, ADR-0037).** A category can name a hosted default symbol (`default_symbol_id`) and map package codes to hosted footprints (`GET/PUT/DELETE /api/categories/{id}/package-footprints[/{package}]`; MCP `get_category_cad`, `set_category_default_symbol`, `set_category_package_footprint`, `remove_category_package_footprint`). A part with no symbol/footprint of its own gets the nearest category's symbol and the footprint its `package` spec maps to (`"0402 (1005 Metric)"` → `0402`); the map is per category, so capacitor and resistor `0402` stay different footprints. Text defaults (`default_symbol_ref`, `default_footprint_ref`) now inherit down the tree too. `GET /api/parts/{id}/eda` and MCP `get_part_eda` report `symbol_source` / `footprint_source` (`part_external`, `part`, `category`, `package_map`, `category_text`, `none`) with the resolved refs; `find_parts_missing_eda`, `get_part`'s `eda`, `export_parts`, the pin/pad check and the part policy count an inherited slot as present. Uploads accept `source=canonical`. `scripts/cad_canonical_seed.py` (run on the owner's PC, dry run by default) copies the listed official KiCad 10.0.6 entries in and wires categories; no part data changes.
- **Several SPICE models per part, with origin and conditions (SM-020 part 2, migration 0091).** `part_spice_models` describes each model: `origin` (vendor, murata_mirror, converted, user), `dc_v`, `temp_c`, `note`. `part_eda.spice_datafile_id` stays the default. `GET /api/parts/{id}/eda` and MCP `get_part_eda` list `spice_models`; written by `PUT/DELETE /api/parts/{id}/spice-models/{datafile_id}` and MCP `attach_spice_model` / `detach_spice_model`.
- **A part created with an MPN is linked to Mouser/DigiKey, or refused.** `POST /api/parts` and MCP `create_part` link the new part to every distributor selling that exact MPN (reusing a cached `catalog_lookup` answer) and fill specs, prices and datasheet; an MPN nobody sells is refused with 422 `part.not_available_from_providers`, and a distributor that could not answer gives a 503. Parts without an MPN stay local. The web create form no longer runs a second refresh when the create already linked.
- **Stored documents on `GET /api/parts/{id}` (edaflow SM-020).** `documents` and `documents_pending`, the same objects MCP `list_part_documents` returns, owner uploads included. Detail only; reading never fetches.
- **Link a part from the lookup answer already held (edaflow SM-017 follow-up).** `POST /api/parts/{id}/refresh-from-provider?stored_answer=true` applies this workspace's cached `catalog_lookup` answer (24 h, in process) without a provider call or asset download, so a part created after a lookup gets that answer's specs and price breaks, stamped with the answer's fetch time. 409 `part.provider_no_stored_answer` when none is held.
- **Hosted footprint size on `GET /api/parts/{id}/eda` (edaflow SM-019).** `courtyard_mm: {w, h, source}` (F.CrtYd bounding box, else the pads') and `footprint_file_url` for the `.kicad_mod`; null when the footprint is not hosted. Read from stored bytes.
- **`prices` and `curated_specs` on the parts REST record (edaflow SM-017, SM-018).** `GET /api/parts` and `GET /api/parts/{id}` carry the stored price ladders as numbers (`prices`, `[]` when none) and the curated specs (`curated_specs`, `{}` when none). Stored rows only; no provider call.
- **`package_spec` on the parts REST record (edaflow SM-016).** `GET /api/parts`
  rows and `GET /api/parts/{id}` carry `package_spec: {package, case}` from
  the stored specs, null when absent, one batched query per page and no
  provider call. netsch compares the case size with the footprint and reads
  parts over REST, which had no specs.
- **Operator and cron jobs no longer log request URLs.** `run_job` set up its own logging at INFO and left httpx at INFO, so `provider-refresh` printed every Mouser request URL, API key included. httpx, httpcore and urllib3 now log at WARNING there too, as in the web app.
- **`provider-refresh --only-unlinked`.** Visits only the parts no provider has ever been linked to, so the local parts can be linked without re-refreshing every linked part.
- **Box intake / audit: pick which 1D code answers the follow-up.** A bag
  label prints several 1D codes (MPN, quantity, Mouser P/N, order), and the
  camera took whichever it decoded first. While a prompt waits, every 1D
  code the camera reads is now listed under the preview and nothing is used
  until the operator taps one. The ZXing scanner reports every code in a
  frame, each debounced on its own, instead of only the first.
- **Box intake / audit: the camera reads 1D barcodes while a follow-up
  prompt waits.** The camera decoded DataMatrix and QR only, so "Scan the
  Mfr. Part No barcode" could be answered by a USB reader but not by the
  camera. While a prompt waits, Code128 and Code39 are on; otherwise the
  camera stays 2D-only, so the bag's other 1D codes (quantity, order) are
  never read as new bags.
- **`catalog_search` says its price and stock are indicative (SM-002).**
  DigiKey's keyword-search data may be up to 24 h old, so DigiKey candidates
  now carry `price_stock_freshness: "indicative_up_to_24h"` and the tool
  description sends agents to `catalog_lookup` for real-time price and
  availability before ordering. Mouser states no figure, so its candidates
  carry no field.
- **Pin/pad findings are classified, and can be accepted per part (SM-008b).**
  The first real pin/pad run (276 parts) failed 12, all on pads without a pin
  that a human would wave through: exposed / thermal pads, NC package pins the
  symbol leaves out, `~` and `M` mechanical pads, connector shell tabs. Each
  finding now carries a `class` — `electrical`, `exposed_pad`, `nc_pin`,
  `shell`, `mechanical` — decided from footprint geometry and pad type first
  (`domain/eda/pin_pad_classify.py`), conservatively: when unsure it is
  `electrical`. `nc_pin` is fail-safe: only pads the footprint marks NC
  (`pinfunction` NC / DNC, `pintype` no_connect) — an NC pin the symbol omits
  on an unmarked footprint (FT232RQ, ISO1042, TPS7A05) still fails until an
  owner accepts it with a note. Only electrical findings fail; a part with only the others is
  the new verdict `pass_with_warnings`. `findings.classified` and
  `electrical_count` / `warnings_count` / `accepted_count` /
  `stale_acceptances` are added; the old finding lists keep their meaning.
  `list_pin_pad_issues` gains `verdict="warnings"` and `all` now includes it.
  Migration 0090 adds `pin_pad_acceptances`: an owner/admin browser session
  accepts a finding on the CAD tab (`POST|DELETE
  /api/parts/{id}/eda/pin-pad/accept`; every API token gets
  `eda.review_requires_owner`; electrical findings need a note). An acceptance
  is tied to both file hashes, so a changed file shows it as stale instead of
  applying it. MCP shows acceptances and never writes them. `not-checkable` is
  documented, in the tool and the server instructions, as NOT a pass.
- **`get_part_eda.symbol_ref` / `footprint_ref` now name the library KiCad is
  actually given.** They were built from the PART's category, while the KiCad
  HTTP library and the PCM package name a hosted entry under its OWN
  category's library — so a part filed under Transistors whose symbol entry is
  uncategorized reported `PCM_SM_transistors:…` while KiCad got
  `PCM_SM_uncategorized:…`. Both `get_part_eda` and `pin_pad_check` now read
  the refs from `kicad_library.part_references`, the emitting code itself.
- **Lifecycle / compliance on the parts REST API (SM-004 parity).**
  `GET /api/parts/{id}` and every `GET /api/parts` row now carry
  `lifecycle` and `compliance`, the same objects MCP `get_part` returns
  (one helper, `lifecycle_compliance.for_parts`; two batched statements
  per list page). REST clients such as netsch's `parts sync` no longer
  read every line as lifecycle unknown. Additive and read-only: no
  migration, no writes; the frontend `PartSchema` accepts both as
  optional.
- **Substitute evaluation state (SM-012).** Migration 0089 adds `relation`
  (pin-compatible | footprint-compatible | functional), `evaluation`
  (not-evaluated | evaluated-ok | rejected, server default `not-evaluated`
  so existing links read not-evaluated), `evidence`, `evaluated_by` and
  `evaluated_at` to `part_substitutes`, with CHECK constraints. REST create
  accepts the fields and `PATCH /api/parts/{id}/substitutes/{sub}` edits
  them; MCP gains `list_substitutes` and `set_substitute_evaluation`
  (member tokens). Shortage rows (MCP `bom_shortages`, builds, reports) keep
  `short_by` / `substitute_available` unchanged and add
  `substitute_available_by_evaluation` and `short_by_evaluated_only`;
  `bom_shortages` adds `covered_by_unevaluated_substitutes`. The part's
  Substitutes tab shows and edits relation, evaluation and evidence.
- **EDA asset metadata and review (SM-010).** Migration 0088 adds
  `eda_asset_metadata`, keyed by a hosted symbol / footprint / 3D model /
  SPICE file AND its sha256, so a new file version reads as `unreviewed`.
  It records `origin`, SPICE `model_kind` (vendor | converted | fitted),
  `simulators`, `valid_for`, `not_valid_for`, `note` and a review
  `{state, by, at, against}`. New MCP tool `set_asset_metadata` (member
  tokens; merge semantics); `get_part_eda` gains `assets`. Review is written
  only by `PUT /api/parts/{id}/eda/{kind}/review` from an owner/admin browser
  session — every API token gets `eda.review_requires_owner`. The CAD tab
  shows the state per file with Mark reviewed / Reject for owners. `source`
  is unchanged and no existing row is rewritten.
- **SPICE binding: polarity and unexported models (SM-009 follow-up).**
  ngSPICE export headers' `Polarity:` line is read; a polarised part on a
  symmetric model, or one whose polarity is not established, reports
  `polarity_needs_person` until `set_spice_binding(positive_pin=…)` names
  the + terminal. A library model with no loadable export is recorded as
  `none` with `subckt` and `export_reason`; `native_reason` is stored.
  `get_part_eda` now always returns `spice_binding` with a `state`
  (`bound`, `native_primitive`, `none`, `free_text`, `unbound`,
  `no_model`), and `list_spice_binding_issues` lists a part with a SPICE file
  attached and nothing bound as `unbound`. REST `GET`/`PUT
  /api/parts/{id}/eda` carry the same `spice_binding` object. No migration.
- **Structured SPICE pin binding (SM-009).** `part_eda.sim_pins` (KiCad
  `Sim.Pins`) was free text nothing checked. Migration 0087 adds
  `part_spice_bindings`: the model's `.subckt` (or `.model`) name and ordered
  ports parsed from the file, a `{symbol_pin: port}` map, the sha256 it was
  checked against and NG-010 header metadata (source, build requirement,
  grade, pin order). New MCP tools `set_spice_binding` (validates the map
  against the symbol and the model with stable `eda.spice_*` codes, then
  derives `sim_pins`) and `list_spice_binding_issues` (read-only, cursor-paged).
  `get_part_eda` gains `spice_binding`; `upload_eda_asset` returns
  `spice_models` for a SPICE file and records an unvalidated binding when it
  attaches one. A part without a model file can be recorded as
  `native_primitive` (built-in R/C/L/D with parameters) or `none` (with the
  fallback to use), and model ports no symbol pin drives are listed as
  `unconnected_ports`. ngSPICE `ngspice-export/1` headers are read (port
  functions, internally unconnected ports, channels, kind/build tokens,
  match, valid_for basis) and an unknown export-schema major is refused with
  `eda.spice_export_schema_unsupported`; manifest `native` records and
  fallback tokens are accepted. Emitted `Sim.*` field names are unchanged and no
  existing row is rewritten: free-text values read as `source: "free-text",
  validated: false`.
- **Why a lifecycle is `unknown` (SM-004 follow-up).** `get_part`,
  `export_parts` and `catalog_lookup` add `reason` to a `lifecycle` block
  whose status is `unknown`, and to a `compliance` block no source answered:
  `never_fetched` (no provider link), `provider_silent` (linked and
  refreshed — `source` and `refreshed_at` now name that provider and its last
  refresh — but no value sent; with a `note`) or `unrecognised` (`raw` maps to
  no status). Mouser fills `LifecycleStatus` only for parts outside normal
  production, so Mouser-only parts read `provider_silent` with a note saying
  so. Status stays `unknown` — silence is not inferred as `active`. Read-only:
  no migration, no new writes, no provider calls, no extra query per part.
- **Bag labels scanned without separators, or without an MPN.** A USB reader
  that drops the label's GS/RS separators ran every field together. A Mouser
  label made for an order with customer part numbers carries only P, no 1P.
  The whole `[)>06K…` string then went to the provider as the MPN, which
  wasted a metered call and reported "not in the library". The parser now
  cuts a separator-less label into fields by value shape. Q, 11K, 1K and 10K
  are digits, 14K is three or more digits (Mouser zero-pads it), 10D/9D are
  YYWW, 4L is two letters and 1V comes last. So `Q10011K…` reads as Q=100 +
  11K, and `14K021PQ201Q10` as line 021, customer P/N `Q201`, qty 10. A field
  is left out when two readings are equally good. 4L is now kept as
  `countryOfOrigin`. A label with no 1P sets `noMpn`; its messages name the
  bag as "Murata · qty 100 · Mouser order 40489709 line 027".
- **Follow-up scan in box intake and audit.** When a scanned label lacks the
  MPN (or, in intake, the quantity), the page plays a distinct two-tone
  "need more info" sound. It shows what to scan next and takes the next
  plain (non-`[)>`) scan or typed text as the answer. The bag keeps the 2D
  label's quantity, order refs and `bag_signature`. Esc or Cancel stops
  waiting, and a new 2D label abandons the prompt and becomes its own bag.
  Box intake and audit also play a short beep for a resolved scan (not for
  camera scans, which already click on decode) and a low
  buzz for a failed one. A **Sound on/off** toggle is remembered in
  localStorage, and the AudioContext starts on the first user gesture. The
  WebAudio helper is `components/scanner/scanSounds.ts`; it has no audio
  files and also plays the camera click. Scan import
  shows the no-MPN message and still offers quick-remove for a known bag.
- **Keyboard-wedge separators on non-US layouts.** Ctrl+] / Ctrl+^ / Ctrl+D
  are also read by physical key, so a reader on a Czech layout no longer drops
  GS. AltGr characters such as `#` are kept. The provider cache and the
  box-scan endpoints refuse a `[)>…` string as an MPN. `bag_signature` is
  unchanged.
- **Lifecycle and compliance as structured fields (SM-004).** `get_part` and
  `export_parts` items gain `lifecycle {status, raw, discontinued, end_of_life,
  source, refreshed_at, alternates?}` and `compliance {rohs, reach, eccn, hts,
  msl, source, refreshed_at, alternates?}`, read from the catalog rows the
  provider refresh already stores (no migration, no new writes). Status is
  normalised to active / nrnd / last-time-buy / obsolete / discontinued /
  preliminary / unknown; manual values say `source: "manual"`; a second
  provider's disagreeing answer is listed under `alternates`.
  `catalog_lookup` records use the same shape (**changed**: `lifecycle.status`
  is now the normalised value with the provider string in `raw`, and
  `compliance` keys are `rohs` / `reach` / `eccn` / `hts` / `msl` instead of
  the provider's spellings). ECCN / HTS / MSL stay unstored (ADR-0034 junk),
  so stored parts read `unknown` for them.
- **`catalog_search`: default order and a package hint (SM-002 follow-up).**
  Without `sort`, DigiKey is now asked for most-in-stock first
  (`QuantityAvailable` descending) — its own order is not relevance — and
  every answer reports `applied_sort` per provider. A package / size token in
  keywords (`0603`, `SOT-23`, …) adds a hint to narrow it with the
  "Package / Case" parametric facet, since DigiKey's keyword matcher does not.
- **Symbol-pin / footprint-pad check (SM-008).** New read-only MCP tools
  `check_pin_pad` (one part) and `list_pin_pad_issues` (cursor-paged audit,
  filter `fail` / `not-checkable` / `all`), and an additive `pin_pad_check`
  key on `get_part_eda`. Every symbol pin number must have a pad and every
  electrical pad a pin; exposed pads, thermal vias sharing a number,
  unnumbered, NPTH and paste/mask-only pads are legal, multi-unit symbols are
  checked as the union of their units, and unpadded `no_connect` pins are
  reported as information, as are unclaimed connector mounting / shield pads
  (`MP`, `MH`, `SH`, `SHIELD`). The verdict is computed on demand from the current
  files and carries their sha256s; nothing is stored and there is no
  migration. Rules in `docs/api/mcp.md#pinpad-check`.
- **`catalog_search` facets on broad DigiKey searches (SM-002 fix).** Production
  returned empty `categories`, `status` and `parametric_filters` for a
  44,740-result search. The parser's field names were right (they match the
  v4 OpenAPI definition and the live recordings we found). DigiKey leaves
  those facets `null` until a search is narrow. `facets.categories` now falls
  back to the candidates' own leaf categories (`categories_from:
  "candidates"`), and a new `hints` list tells the agent to narrow by category
  for parametric filters, and to keep SI-prefixed values such as `100nF` out
  of keywords: DigiKey lists `0.1µF`, so that query returns 0. A DigiKey
  4xx (not 401/403/429) now passes DigiKey's own error text to the agent as
  `provider_message`: sanitised, URL-free and capped at 300 characters. The
  parent-category refusal also gets a hint to use a leaf category. Test
  fixtures now follow the live shape, with sources in their README.
- **BOM sync keys stored designator ranges.** A line the CSV importer
  saved with an unexpanded range (`["C3", "C4", "C6-C8"]`) now matches an
  export's `C3,C4,C6,C7,C8` instead of being archived and re-added; the
  spelling difference alone counts as unchanged. No data migration.
- **Catalogue search for agents (SM-002).** New MCP tool `catalog_search`
  searches DigiKey (KeywordSearch with category, manufacturer, status and
  parametric filters, in-stock / RoHS / datasheet options, sort, limit and
  offset) and Mouser (keyword search with in-stock / RoHS) and returns
  compact candidates per provider — `source`, the provider's own
  `product_url`, `retrieved_at` — plus `total`, DigiKey's `facets`
  (categories, manufacturers, status, parametric filters with ids, names and
  counts) to narrow with, and `applied_filters`. A DigiKey-only filter sent
  to Mouser is refused with `provider.unsupported_filter`. Declared a write
  (quota follows cost), held to the SM-005 quota and pacing; nothing is
  persisted (DigiKey answers kept in-process for 10 minutes per workspace,
  Mouser not at all). Optional `list_categories` returns DigiKey's category
  tree. Contract in `docs/api/mcp.md` ("Catalogue search").
- **Local part documents for agents (SM-016).** Besides the datasheet, the
  hourly `datasheet-backfill` job now downloads a part's application notes,
  technical notes, PCB design notes, programming / reference manuals and PCNs
  as local PDF attachments (`file_type` = the kind). They are queued from
  DigiKey's product `MediaLinks` on create / refresh (documents only — photos,
  videos, EDA / 3D models, HTML datasheets and training pages are dropped) or
  by an agent through the new MCP write tool
  `request_part_document(part_id_or_mpn, url, kind, title?)`, which validates
  the URL's shape, dedups, caps waiting requests per workspace
  (`DOCUMENT_REQUEST_PENDING_CAP`, 200) and never fetches. The new read tool
  `list_part_documents(part_id_or_mpn, kinds?)` lists the part's local PDFs
  (user uploads included) with a `download_url` that works with the same
  Bearer token, plus what is still queued. ADR-0036 extends ADR-0033's any-host
  policy to a cron-only `document` kind; request handlers stay allow-listed.
  Migration 0086 adds `part_datasheets.kind` / `title` / `origin` and the
  `pending` status. New setting `DOCUMENT_BACKFILL_BATCH_SIZE` (default 10).

- **Part image lightbox and local datasheet link.** Clicking the part
  thumbnail in the header now opens the full image in an in-page popup
  (`ImageLightbox`: Esc / backdrop / close button, focus returns to the
  thumbnail, page scroll locked, "Open original" link) instead of a new
  tab; image attachments get the same Preview. The Info tab's "Datasheet"
  link now points at the stored local copy (the `datasheet` attachment)
  when one exists, with the provider URL kept as a small "source" link;
  without one it still links the provider and says "Not downloaded yet".
- **MCP `export_parts` (SM-006).** A read-only tool that enumerates every
  part in the workspace through an opaque cursor (keyset on part id, 1-200
  per page, larger values clamped): id, name, MPN, manufacturer, category
  path, EDA presence with content `sha256` for symbol / footprint / 3D /
  SPICE, and on-hand / reserved / available from the ledger. Audits no
  longer hit the `search_parts` / `find_parts_missing_eda` caps. A cursor it
  did not mint is refused with `mcp.invalid_cursor`. Existing tools are
  unchanged.

- **Catalogue lookup for agents, with a quota policy (SM-001, SM-005).**
  New MCP tool `catalog_lookup(mpn, manufacturer?, provider?)` asks DigiKey
  and/or Mouser about an MPN and returns one record per provider, never
  merged, each with `source`, the provider's own `product_url`,
  `retrieved_at` and `match: "exact" | "fuzzy"` — DigiKey's keyword fallback
  and Mouser's partial matches now say they are fuzzy (`MpnLookupResult`
  gains a `match` key; `found` is unchanged). Nothing is written. It is
  declared a write (quota follows cost), so a read-only token is refused.
  Agent-path calls are paced (1 s per provider per workspace; a call too
  soon is refused with `provider.pacing` and `retry_after_ms`), refused with
  `provider.quota_reserve_reached` when fewer than 200 calls remain today
  (DigiKey's `X-RateLimit-Remaining`, else a local count), and report a
  `quota` object; the UI, scan import and `provider-refresh` are not held to
  the reserve. A DigiKey 403 that looks throttled (Retry-After, or a body
  saying so) is now a ten-minute suspension of that credential for every
  caller (`provider.suspended`; breakers are keyed per credential, so other
  workspaces are unaffected); other 403s are credential errors. Either way
  it is no longer a miss — including a 403
  or 429 from the keyword fallback, which used to read as "no match" — and
  `provider-refresh` halts on it with exit 3. Settings
  `PROVIDER_AGENT_MIN_SPACING_SECONDS`, `PROVIDER_AGENT_QUOTA_RESERVE`,
  `PROVIDER_DAILY_LIMIT_DIGIKEY`, `PROVIDER_DAILY_LIMIT_MOUSER`.
  Contract in `docs/api/mcp.md` ("Catalogue lookup", "Provider quota").

- **`fetch_lcsc` parked for agents.** The MCP tool refuses with
  `eda.lcsc_disabled` unless `MCP_FETCH_LCSC_ENABLED=true` (default false):
  EasyEDA's terms forbid automated access without permission. Name and
  arguments unchanged; the UI's LCSC button (REST) is unaffected.
- **BOM sync in place (SM-011).** `POST /api/projects/{id}/bom/sync`
  (MCP: `sync_project_bom`) diffs an EDA export against the project's BOM
  instead of appending: lines are keyed by designator set, unchanged lines
  are not written, changed ones are updated under the same id with one
  audit row naming the fields, and lines no longer in the export are
  archived (`archived_at`), not deleted, so builds keep their stage lines.
  `dry_run` returns the diff without writing. BOM import now also accepts
  the KiCad `StockManager` URL (`…/parts/<uuid>`) as an `id_code`, and
  its MPN match no longer requires the row's manufacturer to agree (MPN is
  unique per workspace; the manufacturer only breaks ties).
  Shortage, reservation, kitting, `get_project_bom` and
  `GET /api/projects/{id}/entries` skip archived lines (the latter takes
  `?include_archived=true`). No migration.
- **Workspace part policy.** The workspace now defines which fields a part
  must have, instead of every client deciding for itself. Admins edit the
  rules under Settings → Workspace → Part policy (`PUT /api/part-policy`);
  each rule names a field (part columns, or `datasheet` / `eda.symbol` /
  `eda.footprint` / `eda.spice` / `eda.model3d`), a scope (categories with
  their subcategories, part types), `when` — `create` refuses the part,
  `complete` only reports it — and a hint telling an agent where to find
  the value. `POST /api/parts` answers `422 part.policy_violation` with a
  structured `missing` list; `POST /api/parts/validate` is the dry run and
  `GET /api/parts/{id}/policy-status` says what a part still lacks. MCP
  gains `get_part_policy`, `validate_part` and `part_policy_status`, and
  `create_part` returns the `missing` list as a result (plus `footprint`
  and `notes_markdown` arguments). Stored on `workspaces.part_policy`
  (migration 0085, nullable, no backfill): an empty policy changes nothing.
  ADR-0035; contract in `docs/api/part-policy.md`.

- **Box intake and box audit.** Two scan modes on every storage
  location ([phase 15](docs/phases/15-box-intake-and-audit.md)).
  - **Intake** (`/storage/:id/intake`, "Scan into here") adds each
    scanned bag as its own lot. It covers parts already in the library,
    which scan-to-import used to skip as `duplicate` without adding
    stock, and creates unknown parts from the provider. A bag recorded
    in another box is moved rather than duplicated, and parts can also
    be added by MPN + quantity.
  - **Audit** (`/storage/:id/audit`) ticks off recorded bags as they
    are scanned, with editable counts, and lists the bags that were
    never scanned. Each of those can be written off (adjust to 0),
    moved or kept; everything is applied in one transaction.
  - New endpoints `POST /api/storage/{id}/scan/resolve`,
    `POST …/intake`, `GET …/bags`, `POST …/audit`.
  - Both pages also accept USB / Bluetooth keyboard-wedge barcode readers.
    Nothing ever implemented the reader support the user docs claimed.

- **3D models sit on their footprints.** A model linked on the CAD tab
  carried no placement, so the KiCad package appended it at zero offset
  and rotation — and SnapEDA STEPs, typically Y-up and centred on their
  own origin, stood on edge half inside the board (14 of 19 such links in
  production). The link row now stores a `placement` (migration 0084),
  fitted from the STEP's bounding box against the footprint's courtyard
  or pads (`domain/eda/model_fit.py`); a model that already fits keeps
  the vendor's placement, a WRL copies its STEP sibling, and a footprint
  that places the model itself still wins. The vendor-zip importer now
  attaches a SnapEDA STEP the footprint never named (one footprint + one
  unclaimed model) with a fitted placement, and the package no longer
  appends the other format of a model the footprint already places.
  Existing links: run the operator job `model-placement-fit` (dry run
  first).

- **Spec columns moved into the parts table's Columns menu, and a bare
  root category now offers its whole class.** Two halves of one bug: the
  per-category spec keys had a picker of their own in the category bar
  that nobody found, and selecting the root *Capacitors* offered no spec
  keys at all because that category resolves to no schema slug. The
  toggles now live in a **Specs** section of `DataTable`'s Columns menu
  (a new `extraColumnSections` prop, so the component was extended
  rather than forked) — the part fields above it keep their per-browser
  visibility, a spec tick is still a PATCH on the category that everyone
  sees. And a root that names a component class but no subtype answers
  with the union of that class's slugs: `capacitance`, `dielectric`,
  `esr` and the rest, each badged with the subtypes that define it, each
  mandatory only where every subtype agrees. `GET
  /api/categories/{id}/spec-schema` gained `class` and a per-key
  `slugs`; `PATCH list_columns` accepts any union key; sorting the root
  by `capacitance` orders ceramics and electrolytics together, by
  number. Read-side only — nothing changes about which slug a part
  resolves to on import. ADR-0034.
- **`provider-refresh --include-unlinked` links the parts nobody ever
  asked a vendor about.** The sweep's scope was parts a provider already
  knows; the flag widens it to active parts with no `part_provider_links`
  row and no `linked_provider` — 34 of ours carry an MPN, one does not.
  Each is asked of the workspace primary first and then of every
  secondary with credentials, exact-MPN only. This is the one case where
  the PRIMARY may claim a part it has never owned, because such a part
  has no primary to displace and no provider-written column to
  overwrite: the claim writes the linkage columns, flips the derived
  `part_type`, fills a NULL category and writes the canonical specs and
  assets, while `manufacturer`, `footprint` and `description` are filled
  only where the part is silent (empty, or holding nothing but its own
  MPN). A typed description survives, as does
  `description_locally_edited`. A part with no MPN gets one `skipped`
  line naming the reason rather than being absent from the report.
  `docs/runbooks/provider-refresh.md` — "Linking local parts".
- **A resistor's construction is a canonical spec.** The `resistor`
  schema gained an optional `technology` key reading DigiKey's
  `Composition` — the most frequent unmapped raw key in the catalogue at
  64 rows — and Mouser's `Technology` / `Resistor Type` / `Composition`.
  The value is the vendor's own words ("Thick Film", "Wirewound", …):
  these are names rather than quantities, so there is no normalisation
  table and no numeric sidecar. It is a seeded `kicad_fields` entry for
  Resistors and deliberately NOT in the `value_template`. `spec-normalize`
  re-keys the existing rows on its next run.
- **`Features` feeds `automotive` when it carries an AEC-Q token.** Some
  vendors file `AEC-Q200` under `Features` rather than `Ratings` or
  `Qualification`, and those rows were left raw. Unlike the other two,
  `Features` was never on the junk denylist, so a value the extractor
  refuses stays on the Specs tab verbatim instead of being dropped. A
  refusal is also no longer allowed to win a key: alias resolution walks
  on to the next spelling present, so `Ratings: Moisture Resistant` next
  to `Features: Automotive AEC-Q200` reads the qualification off the
  second instead of leaving the key empty.

- **The parts list can show a category's specs as columns, and sort by
  them.** Filter `/parts` to a category and a "Spec columns" control lists
  that category's canonical spec keys; ticking one adds a column, and the
  choice is saved on the category (`part_categories.list_columns`, alembic
  0083) so everyone in the workspace sees it rather than one browser. A
  spec column's header carries its unit (`Resistance (Ω)`) and clicking it
  sorts **server-side** across every page: `GET /api/parts` grew
  `spec_columns=key1,key2` and `sort=spec:<key>&dir=asc|desc`, which LEFT
  JOIN the part's `custom_fields` row and order `value_num NULLS LAST,
  value NULLS LAST, id` — so `10 kΩ` sorts before `100 kΩ` instead of after
  it, a unitless key still sorts alphabetically, and a part with no such
  spec is last either way. The cursor carries the whole `(value_num, value,
  id)` seek position plus a signed scope naming the key, the direction and
  the category filter, so paging a sorted list neither repeats nor drops
  rows and a cursor from a different sort is a 400 rather than a silent
  wrong walk. The sort is a scan and a top-N sort, not an index read —
  0.35 ms at 400 parts, 18.5 ms at 20,400, accepted deliberately because
  no index can order an OUTER join's NULL-extended rows. A category can
  also save a default sort
  (`list_sort`), and both settings inherit from the nearest ancestor that
  sets them. `GET /api/categories/{id}/spec-schema` is the new read that
  says which keys a category has, resolved up the tree. Values for a whole
  page cost one query; without `spec_columns` the response is unchanged.
  ADR-0034.

- **`provider-refresh` re-asks the providers about parts imported before
  the importer knew what it knows now.** A new operator-run job sweeps
  every active, linked part with an MPN in a workspace and writes back
  what the providers answer today — part columns on the primary tier, a
  category where there was none, canonical specs, missing assets —
  through exactly the same `refresh_part` the refresh route calls, so
  the tier and namespace rules are decided once. It is `--dry-run` by
  default with the lookups done for real inside a rolled-back savepoint,
  sleeps 750 ms between calls, commits per batch of 25 parts, and stops
  at exit 3 when a provider reports it is out of quota with everything
  finished so far kept, and downloads no assets at all on a dry run. Every
  pair needs an EXACT MPN match, because DigiKey falls back to a keyword
  search and a near miss would write another product's specs onto the
  part. `--link-missing-providers` also asks the SECONDARY providers a
  part is not linked to; it never promotes one to primary, which would
  rewrite six part columns from a provider nobody chose for that part.
  Each (part, provider) pair writes inside its own savepoint, so a
  statement Postgres rejects — most realistically the vendor's spelling
  of an MPN colliding with a sibling part on `uq_parts_ws_mpn` — is one
  `error` row and a sweep that carries on, not a 25-part batch that
  commits nothing. The vendor's MPN is stored stripped.
  `docs/runbooks/provider-refresh.md`; ADR-0021.
- **The refresh sequence moved out of the route.**
  `domain/parts/services/provider_refresh.py::refresh_part` is now the
  one implementation, and `POST /api/parts/{id}/refresh-from-provider`
  keeps only its status codes, envelope and rate limit. No response
  changed.
- **`run_job` grew a third exit code.** Exit 3 means "a job stopped on
  purpose and can be re-run later", which a runbook step has to tell
  from a clean finish and from a usage error. `JobSpec.extra_flags` now
  records, per flag, the value that means "not given": `--sleep-ms 0` is
  a real choice, so "not given" could no longer be spelled as "falsy".

- **The spec schema covers active components.** ICs, connectors, crystals,
  fuses, switches, transformers and mechanical parts had no canonical
  schema at all: every value on them was kept verbatim, so nothing sorted
  and no key could be reported missing. Seven slugs now name what each
  class is supposed to have, and `category-seed` grew the seven matching
  roots (21 seed rows to 28) with their reference designators, footprint
  filters and `kicad_fields`. Crystals and fuses get a stock
  `Device:Crystal` / `Device:Fuse`; ICs, connectors, switches,
  transformers and mechanical parts deliberately get none, because a
  default that is wrong for every part in the class is worse than falling
  through to the part's own symbol. Importing a DigiKey connector now
  files it under Connectors and normalises its pitch to `2.54 mm`.
- **Seven optional spec keys common to every category**: `height`,
  `length`, `width`, `pin_count`, `pin_pitch`, `automotive` and
  `device_marking`. Three of them read part of a value rather than all of
  it — a `Size / Dimension` of `0.126" L x 0.063" W (3.20mm x 1.60mm)`
  fills both the length and the width, dimensions prefer the metric
  equivalent the vendor printed next to the inches, and `Ratings` yields
  its AEC-Q qualification or nothing. `Ratings` and `Qualification` came
  off the junk denylist for that last one; a value with no AEC-Q token in
  it is still dropped rather than kept as prose.
- The value parser reads newtons, volt-amperes and cycle counts, and
  takes the leading term of a conditioned rating however the vendor
  separated it (`2A @ 125VAC`, `50mA at 12VDC`, `3A/250VAC`). A
  fraction and a slash inside a unit symbol are not conditions: `1/16W`
  is still a sixteenth of a watt and `100ppm/°C` is still one quantity.
- **`spec-normalize` gained an `add` action.** The schema's one-to-many
  alias needs an INSERT, not a second rename: `Size / Dimension` answers
  both `length` and `width` and a part carries one row for it. The first
  canonical key renames that row, the second gets a copy. Reversing an
  `add` line is a DELETE — see the runbook.

- **Part names now say what the part is.** `parts.name` is the canonical
  identity: a part whose category carries a `value_template` is named by
  that template behind the category's class letter (`R 10 kΩ 1% 0603`),
  and everything else by its MPN. The manufacturer has its own column
  and the supplier's copy stays in `description`, which is where the
  127 prod parts named `RES SMD 10K OHM 1% 1/16W 0603` got their name
  from. `domain/parts/naming.py` is the single definition; provider
  import and BOM auto-create apply it at creation, and a user-supplied
  name is never rewritten. Importing a resistor from DigiKey now files
  it under Resistors, normalises `Resistance: 10 kOhms` to
  `resistance: 10 kΩ` and names it `R 10 kΩ 1% 0603`, none of which is
  a string the provider sent. A template renders a name only when every
  one of its placeholders resolves — a partial render is what would name
  every half-specified resistor in a workspace `R 0603` — so a part whose
  specs fall short keeps its part number. A project's words for a BOM
  line stay on the line — `ProjectEntry.name` already carried the BOM's
  "part" column, so BOM auto-create simply stops copying it onto the part
  when the row has an MPN.
- **`run_job part-rename`** converts an existing catalogue, the fourth
  operator-run job: reporting by default, renaming only with `--apply`,
  which it refuses without `--report` because it rewrites `parts.name`
  in place. Two rules keep it from destroying text. A hand-typed
  (`free`) name is reported but not renamed unless `--include-free` is
  passed, being the one class an import never produced; and a part that
  already carries an `alias` custom field is skipped rather than
  renamed, since `uq_cf_unique` allows one row per key and the old text
  would have nowhere to go. Everything else parks its old name in a
  `manual` `alias`, including the `description` class — that column
  looks self-preserving and is not, being provider-owned on a linked
  part. The CSV says per row where the old name ended up and why
  anything was skipped. Re-running is a no-op, which matters because
  most parts reach only their MPN until `spec-normalize` has re-keyed
  their provider spec rows; those are reported as
  `template_unrenderable` and renamed the rest of the way on a later
  run. `--apply` writes one audit row per workspace carrying counts
  only. `--include-free` is the first flag only one job reads, declared
  through `JobSpec.extra_flags` and refused by name for every other job.

- **`spec-normalize` re-keys the specs that pre-date the schema.** A new
  one-off `run_job` backfill does in bulk what a refresh does one part at
  a time: it moves existing `custom_fields` rows onto their canonical key
  with a parsed value and a `value_num` sidecar, archives customs codes
  and `-` placeholders, stamps `custom_fields.provider` on every
  canonical row it writes, and files parts that have no category from
  their provider's taxonomy. It is `--dry-run` by default and writes
  nothing in that mode; the CSV it produces (per-change lines, counts per
  workspace, and the raw keys the schema had no alias for) is the review
  step before `--apply`. Nothing is ever deleted, `manual` and `override`
  rows are invisible to it, a category a user chose is never overridden,
  and a second run reports zero changes. `--apply` requires `--report`,
  because the CSV is the only record of the values it replaces.
  `--workspace` narrows it to one tenant. Runbook:
  `docs/runbooks/spec-normalize.md`; ADR-0034.
- **Provider specs are normalised on import and refresh, and imported
  parts get a category.** `domain/parts/services/spec_reconcile.py` is now
  the single writer for a provider payload, used by both the create path
  and the refresh route. Specs land under their canonical key with a
  parsed value and a numeric sidecar (`Resistance: "10 kOhms"` becomes
  `resistance: "10 kΩ"`, `value_num = 10000`); customs codes and `-`
  placeholders are never written and existing ones are archived; price,
  stock and packaging keep the exact keys and namespaces the Sourcing tab
  reads. **Both DigiKey and Mouser now write canonical specs**, so a
  workspace with two providers gets both their parametric data on one
  Specs tab — a contested key is resolved by precedence (DigiKey beats
  Mouser) recorded in `custom_fields.provider`, not by whoever refreshed
  last. A part with no category is filed from the provider's own
  taxonomy: `Chip Resistor - Surface Mount` → `Resistors`,
  `Ceramic Capacitors` → `Capacitors / Ceramic`, falling back to the root
  of the path and never creating a category. When nothing resolves, the
  response carries `category_suggestion`. Part detail and list rows gain
  `spec_incomplete` / `missing_specs` — the mandatory keys the part's
  category says it should have and nobody supplied. The refresh response's
  `summary` also carries `archived`, `restored` and `dropped`, so an API
  client can tell "the vendor sent it and we did not store it" apart from
  silence; the toast in the UI still reports added / updated / removed. See
  ADR-0034 and the A3 amendment to ADR-0031. The 9,377 existing rows are re-keyed by a
  part's next refresh, or in bulk by the `spec-normalize` backfill,
  which landed with it.
- **One symbol per class in the KiCad chooser, and a category tree to hang
  it off.** Every vendor zip a workspace imports ships its own schematic
  symbol, and the KiCad document prefers a hosted symbol over the category
  default — so eighty imported resistors meant eighty `R` symbols, all
  drawing the same box. Two operator-run jobs fix that, both dry-run by
  default. `category-seed` gives a workspace the passive tree (Resistors;
  Capacitors / Ceramic, Electrolytic, Tantalum, Film; Inductors / Power,
  Ferrite bead, Common-mode choke; Diodes / Rectifier, Schottky, Zener, TVS,
  LED; Transistors / BJT NPN, BJT PNP, MOSFET N, MOSFET P), each row
  carrying a `refdes_prefix`, a stock `Device:*` symbol reference,
  footprint filters, and the `value_template` / `kicad_fields` that render
  the schematic `Value` from canonical specs. Pointing at KiCad's own
  `Device` library means no symbol bytes ship for a passive at all.
  `symbol-collapse` then clears `part_eda.symbol_id` on exactly the parts
  whose symbol came from a vendor zip and whose category now has a default
  to fall back on. Neither job renames, re-parents, overwrites a value a
  user set, or deletes anything: a collision is reported, not resolved.
  `run_job` grew `--dry-run` (the default), `--apply`, `--workspace` and
  `--report <path>`; a dry run ends in ROLLBACK and still writes the
  report, and a scheduled job handed those flags exits 2 rather than
  ignoring them. `docs/domain/categories.md` is the new page.

- **The manual now has a page on connecting an AI assistant.**
  `docs/user/agents.md` ships in `/help` and covers what an assistant can
  do with a workspace, minting the token, the client config snippet, the
  read-only versus full-access trade, and the refusals that read as
  failures but are not — a duplicate part number comes back as the
  existing part, a part with a mandatory storage location refuses stock
  anywhere else, and a token cannot leave the workspace it was minted in.
  The first troubleshooting step for a rejected connection is the
  `${STOCKMANAGER_TOKEN}` pitfall: many clients send header values
  verbatim and never expand the variable. Linked from the manual index
  and from the **Not KiCad — AI agents** card in **Settings → KiCad
  setup**.
- **`docs/api/mcp.md` gained Workflows and a required-arguments table.**
  Four ordered call sequences (author a part from an MPN, add stock, wire
  CAD data, check a BOM) and one table of every tool's required and
  optional arguments with the refusals each one actually raises. Two
  things the page previously left implicit are now stated: there is no
  provider-lookup tool on this surface, so `create_part` is the first
  call and not the second; and `get_part_eda` must precede `set_part_eda`,
  which replaces a whole configuration and writes every omitted argument
  as its default.
- **The MCP session `instructions` now brief the model on call order**
  rather than only on the tool inventory, and name every write tool.
  `tests/test_mcp.py` pins both — a renamed or added write tool that
  never reaches the briefing fails the suite — and caps the length, since
  this string is paid for on every session.
- **MCP: an assistant can now create a part.** Three write tools —
  `create_part`, `set_part_category`, `set_part_specs` — close the gap
  that made the server read-mostly for anything starting from a
  schematic: there was no way to add a part, file it, or record what it
  is. `create_part` turns the REST surface's duplicate-MPN 409 into a
  success carrying the part that already holds the MPN, because "it is
  already there" and "your call was wrong" have to be distinguishable to
  a model. `set_part_specs` writes `manual` custom-field rows and never
  touches ones a parts provider owns, reporting those back under
  `skipped_provider_owned`; reserved and `digikey:`/`mouser:`-prefixed
  keys are refused (ADR-0031). The create rules moved out of
  `api/routes/parts_core.py` into
  `domain/parts/services/create_part.py` so the route and the tool
  cannot drift on the name/MPN defaulting, the MPN pre-check or the
  workspace checks on the supplied category and storage ids.
- **`parts.mpn`, `manufacturer` and `internal_part_number` are now
  length-checked by the schema**, on create and on patch, at the column
  widths (200 / 200 / 120; `name` was already capped on create but not
  on patch). An over-long value used to reach Postgres and come back a
  `DataError` — a 500 for what is plainly a bad request.
- **`part_type` now follows the provider link** (`0080`). The column was
  written once, at creation, and never again — so a part created `local`
  that a supplier lookup later linked kept saying `local`, and the type
  pill renders the raw column. 160 of 324 prod parts were in that state.
  `domain/parts/part_type.py` re-derives `linked` / `local` from
  `linked_provider` at both transitions (the primary branch of
  refresh-from-provider, and the unlink PATCH) and writes one
  `part.type_synced` audit row per change; migration `0080` fixes the rows
  that already drifted. `meta` and `sub_assembly` are user-declared roles
  and are never rewritten, even on a part that carries a provider link.
  The type pill in the part header, the parts list and the list preview
  now names the provider too (`linked · DigiKey`) through one shared
  helper, `web/src/lib/partType.ts`; the parts-list column still sorts,
  searches and exports on the raw value. The downgrade is a deliberate
  no-op — the old values were wrong and unrecorded.

- **Canonical spec schema for provider specs (foundation, no behaviour
  change yet).** Provider specs are stored verbatim, so the Specs tab
  carries TARIC and CNHTS customs codes, ~1,000 rows whose value is
  literally `-`, and three spellings of the same resistance. New
  `domain/parts/spec_schema.py` names the canonical specs per category
  (resistor, ceramic/electrolytic/tantalum/film capacitor, inductor,
  diode/schottky/zener/TVS, LED, BJT, MOSFET), the DigiKey and Mouser
  field names that feed each one, the junk denylist and the
  catalog-vs-spec boundary; `spec_values.py` turns `10 kOhms`,
  `0.063W, 1/16W` and `26mOhm Max` into a base-unit number plus one
  canonical display string. Migration `0081` adds nullable
  `custom_fields.provider` and `custom_fields.value_num`. Nothing calls
  the new code yet — import and refresh are wired up in a follow-up.
  ADR-0034.
- **A KiCad symbol's `Value` can now come from the part's specs.** Most of
  the library is imported, and an imported part is named after the
  provider's description — so the schematic drew
  `RES SMD 10K OHM 1% 1/16W 0402` where an engineer expects `10 kΩ 1% 0603`.
  Part categories gain `value_template` and `kicad_fields` (migration
  `0082`): `{resistance} {tolerance} {package}` renders the Value from the
  part's own custom fields, and listed spec keys are also emitted as hidden
  symbol fields (`voltage_rating` → `Voltage Rating`). A hand-typed
  `part_eda.value` still wins, and a category with neither column set
  behaves exactly as before. The rendered value joins `keywords`, so the
  symbol chooser finds the part by what it is. Both columns are
  NULL-means-inherit up `parent_id`. Set them in Settings → Categories.
  Nothing is seeded; the PCM package is unchanged (it ships library
  entries, not parts, so `PACKAGE_FORMAT` did not move).
- **KiCad's category list now shows the tree.** A subcategory is named by
  its full path — `Capacitors / Ceramic` — and the rows come back
  depth-first. The httplib category document is `{id, name, description}`
  with no field for a parent, so a nested library was previously a flat
  list of leaf names.
- **PCM package: 3D models linked on the CAD tab now ship in the
  footprint.** Linking a STEP or WRL to a footprint wrote a join row
  only, so the packaged `.kicad_mod` carried no `(model …)` node and
  KiCad showed no model for footprints linked by hand (the zip importer
  already wrote the node). The build appends a node for every linked
  model the bytes don't already name. Package format 3, so installed
  copies are offered the update.
- **Datasheet fetches now send a User-Agent** (ADR-0033 postscript). The
  first production backfill stored zero of 249 external datasheets: httpx
  identifies as `python-httpx/…` and Akamai-fronted vendor origins answer
  403. Measured across 8 vendor hosts, the pinned IP-literal request shape is
  **not** the problem — it gets byte-identical results to a plain hostname
  request everywhere, so the DNS-rebinding protection stays untouched.
  `ASSET_FETCH_USER_AGENT` defaults to the crawler-convention
  `Mozilla/5.0 (compatible; stockmanager-datasheet-fetcher/1.0; +$APP_BASE_URL)`.
  Also: connect and read timeouts are now separate (10s / 20s), the
  wall-clock budget is 45s (batch size 12 → 10 to stay inside `timeout 600`),
  and a per-run per-host failure breaker stops one refusing vendor burning
  the retry budget of every part that cites it — it records one
  `part.datasheet.host_blocked` audit row instead. Permanent failures (404,
  410, non-HTTPS, non-PDF, oversize) now retire a row immediately instead of
  being retried for five days; 403/429/5xx/timeout stay retryable.

- **Local datasheet store** (`0079`, ADR-0033) — datasheets are now
  downloaded into the content-addressed asset store and registered as
  `attachments` rows (`file_type='datasheet'`), instead of being hot links
  to a manufacturer site. **Security-relevant:** the SSRF host allow-list in
  `domain/parts/services/assets.py` no longer applies to datasheets fetched by
  the cron backfill — the relaxation needs an explicit `allow_any_host=True`
  that no request handler passes, so nothing a user can trigger reaches a
  non-allow-listed host. It was blocking essentially every real datasheet —
  249 of 257 prod datasheet URLs live on 40+ manufacturer domains and only 7 were
  allow-listed, so 5 PDFs had ever landed on disk. Images keep the
  allow-list unchanged. What replaces it: the hostname is resolved **once**
  and the request is issued against that validated IP literal (`Host:` and
  TLS SNI/cert verification keep the real name), closing the
  DNS-rebinding window the old resolve-then-reresolve check left open;
  plus HTTPS-only, `follow_redirects=False`, no `user:pass@` URLs, the
  10 MB streaming cap, magic-byte validation, PDF-only for datasheets, and
  a per-host throttle. Read ADR-0033 before touching any of it.
  New `part_datasheets` table carries the fetch bookkeeping (`status`,
  `attempts`, `failure_code`) plus a `derived` JSONB slot so the planned
  Datalab markdown/JSON conversion needs no further migration. New
  `datasheet-backfill` job runs in a new `backend-cron-datasheets` sidecar
  (ADR-0021) — resumable, idempotent, `DATASHEET_BACKFILL_INTERVAL_SECONDS=0`
  disables it.

- **PCM package: symbol `Footprint` fields are re-pointed at packaged
  footprints.** Symbols imported from a vendor library kept the vendor's
  footprint nickname (`NSW:…`), which the installed package never
  registers, so every placed symbol reported a missing footprint. The
  build now rewrites the field to `PCM_SM_<slug>:<entry>` when the entry
  is a footprint the package ships; references to anything else are left
  as stored. The package version's major is now `pcm.PACKAGE_FORMAT` (2),
  so already-installed copies are offered the update.
- **More selectable columns on the parts list** — the `/parts` table grew
  from nine defined columns to eighteen while the seven it *shows* by default
  are unchanged: every new column is **hidden by default** and picked from the
  "Columns" menu. Nine new ones: internal P/N, available, low-stock threshold,
  provider, distributors, published, serialized, last refresh, and last change —
  alongside the category column (full tree path, resolved client-side against
  the list the rail already fetches). `GET /api/parts` list rows gained
  `updated_at` (the mixin-maintained "last change" — no migration) and
  `provider_links`, the latter loaded in **one batched query per page** rather
  than per row. `[]` on a list row means "no distributor knows this part";
  responses that never load the links (create-part) still omit the key.
  No schema change.
- **Hierarchical part categories** (`0078`) — `part_categories.parent_id`,
  a self-referencing FK with `ON DELETE SET NULL` and a
  `part_categories_parent_workspace_check` BEFORE trigger (SQLSTATE
  `WS001`). Categories now form a KiCad-library-style tree: a rail on
  `/parts` filters the list (`?category=<id>`, deep-linkable), and
  `GET /api/parts` gains `category_id` + `include_descendants` (default
  **true** — clicking a branch node includes everything filed beneath it).
  Cycles, self-parents and a 6-level depth cap are enforced in Python
  (`domain/categories/tree.py`) rather than by a recursive CTE, which this
  repo still has none of. **Archiving or deleting a mid-tree category
  promotes its direct children to the root; it does not cascade** — the
  confirm dialog names them.

## 2026-09 — KiCad libraries and the agent API

Nine PRs, migrations `0067`–`0069`. Rationale in
[`docs/phases/14-kicad-and-agent-api.md`](docs/phases/14-kicad-and-agent-api.md).

- **Part categories** (`0067`) — a workspace-scoped grouping carrying the
  per-category KiCad defaults (refdes prefix, symbol/footprint refs,
  footprint filters) and the `library_slug` every generated library name
  is built from. `parts.category_id` is guarded by a BEFORE trigger, the
  second DB-enforced workspace-isolation rule.
- **The EDA domain** (`0068`) — `eda_symbols`, `eda_footprints`,
  `eda_datafiles`, `eda_footprint_models` and `part_eda`; a separate
  text-CAD storage lane (the attachment magic-byte allow-list is
  unchanged); an in-house s-expression tokenizer; the part **CAD** tab.
- **Vendor and LCSC import** — SnapEDA, Component Search Engine and
  UltraLibrarian zips are detected by layout and imported whole; LCSC
  part numbers are fetched and converted through `easyeda2kicad`. A bad
  member is a skip note, not a failed import. Legacy KiCad 5 `.lib`
  libraries are refused with the `kicad-cli` upgrade command in the
  message.
- **Personal access tokens** (`0069`) — the non-cookie credential for
  KiCad, scripts and agents, with a `read_only` flag enforced at the
  single auth choke point. [ADR-0029](docs/adr/0029-api-tokens-and-csrf-exemption.md).
- **KiCad HTTP library** (`/kicad-api/v1`) — the `kicad_httplib`
  protocol: `GET`-only, raw JSON outside the app envelope, one
  indistinguishable 404 for every failure. Plus
  `GET /api/eda/kicad-setup` and the generated `.kicad_httplib` file.
- **KiCad PCM repository** (`/kicad-api/pcm/{token}`) — a per-workspace
  add-on package serving the library files the HTTP library only names.
  The credential rides the URL because the Plugin & Content Manager
  sends no headers, so **only `read_only` tokens are accepted there**;
  archives are byte-deterministic and content-addressed on disk.
- **Agent REST enablement** — token auth across the whole `/api`
  surface, with [`docs/api/agents.md`](docs/api/agents.md) as the entry
  point for non-browser clients.
- **MCP server at `/mcp`** — mounted in-process, same credential, named
  tools over the same services. `MCP_ENABLED=false` unmounts it
  entirely. [ADR-0030](docs/adr/0030-mcp-server-surface.md).
- **KiCad setup page** (`/settings/kicad`) — builds the
  `.kicad_httplib` download, the PCM repository URL and the SPICE path
  variable from a token pasted in the browser. The plaintext never
  returns to the server.
- **About page and in-app manual** (`/about`, `/help`) — the frontend and
  backend build identifiers side by side (both the deploy's 12-char git
  SHA, so a half-applied deploy shows up as a mismatch), the top of this
  file as "Latest changes", and the `docs/user/` shelf rendered inside the
  app. `GET /api/version` is the backend half; the manual is inlined into
  the bundle at build time by `web/scripts/copy-docs.mjs`.
- **Deploy gates** — the deploy job now fails loudly on a stale web
  image: a health gate polling `/api/health`, and a routing gate
  requiring `/kicad-api/v1/` to answer JSON rather than the SPA shell.
  A `< /dev/null` on every deploy child that could read stdin fixes an
  SSH heredoc consuming the rest of the script and exiting green.

## 2026-05 — feedback brief fixes

- **E2E-1 / #686** Playwright E2E now has smoke/core/nightly project
  tiers, shared authenticated fixtures and seed/mock helpers, an advisory
  label-gated `playwright-core` CI job, and a scheduled nightly workflow.
- **SA-2b / #538** Refresh now prunes overrides whose target offer disappeared
  upstream; info toast surfaces the count.
- **SA-10b / #539** Convert-orders route now uses explicit `raise_http` +
  `ErrorCodes.*` instead of the legacy `_error_response` mapper.
- **SA-8b / #535** Split PurchasePlanReviewPage to keep sourcing files under 300-LOC headroom cap.
- **SA-MED / #512** Sourcing cleanup tightened service-layer workspace
  guards, archived-project refresh filtering, raw Decimal wire prices, hashed
  TrustedParts user-agent workspace identifiers, budget-counter locking, and
  removed the deprecated `est_purchase_cost` sourcing capacity alias.
- **SA-12 / #504** Sourcing alerts now return `{ items, total, limit, offset }`
  with 50-row default pagination and frontend next/previous controls.
- **SA-13 / #505** Purchase-plan conversion is now capped at 10
  conversions/minute per workspace, and sourcing distributor filters reject
  requests with more than 25 values before provider fanout.
- **SA-14 / #506** Sourcing alert evaluation now batches identical
  workspace-scoped TrustedParts queries by canonical query hash.
- **SA-19 / #511** Workspace sourcing country and currency defaults now use
  active-list selects, with backend validation for non-active codes.
- **SA-17 / #509** Production cron sidecar jobs now have a 600-second
  per-run timeout that logs exit 124 on timeout while preserving cadence.
- **SA-15 / #507** TrustedParts, Mouser, and DigiKey outbound calls now share
  bounded retry backoff for 429/503 and transient connect/read timeout failures.
- **SA-18 / #510** Project Sourcing Lifecycle, Supply chain, and RoHS risk
  pills now include hidden Lucide icon prefixes so severity is not conveyed by
  colour alone.
- **SA-11 / #503** Sourcing alert create requests now validate threshold shape
  from the parent `alert_type`, returning 422 field errors for malformed
  thresholds before an alert can be persisted.
- **SA-16 / #508** Sourcing cache keys now include full workspace/provider
  request shape and TrustedParts credential rotation purges matching cache rows.
- **SA-10 / #502** Sourcing route-mapped failures now include stable
  top-level `code` discriminators, and the frontend switches on those codes
  for rate-limit, stale-plan, and currency-mismatch UX.
- **SA-8 / #499** Decompose ProjectSourcingPage into a feature folder.
- **SA-6 / #497** Project Sourcing now runs the audited BOM sourcing POST only
  from an explicit Source click, preserving the display cache without
  remount/focus/filter-change refetches.
- **SA-9 / #500** Purchase plan review now stores plan snapshots in a
  TanStack Query cache keyed by plan id, with direct-link reload hydration.
- **SA-1 / #492** Sourcing capacity now treats mixed-currency BOM totals as
  unknown instead of silently using the first currency.
- **SA-2 / #493** Fix PurchasePlanReviewPage refresh silently wiping user
  overrides; add error toast on failure.
- **SA-3 / #494** Sourcing alert notifications now commit `last_notified_at`
  before SMTP dispatch, trading one missed outage email for duplicate suppression.
- **SA-7 / #498** Project Sourcing modals now share an accessible dialog shell
  with focus trap, ESC close, backdrop dismiss, and focus restoration.
- **SX-10 / #485** Project Sourcing capacity now shows cost per single BOM
  alongside total BOM cost and short-quantity price to pay.
- **SX-12 / #487** Project Sourcing now uses the four-level TrustedParts
  risk vocabulary, including a light-green Low-Med band and header popover
  legends for Lifecycle and Supply chain risk columns.
- **SX-11 / #486** Project Sourcing coverage variant prices now represent the
  purchasable covered lines for the returned distributor combo, including partial
  coverage, and the UI labels partial totals as covered-line prices.
- **SX-5 / #480** Project Sourcing keeps the legacy distributor coverage matrix
  shortfall-based while the fewest-distributors variant continues to apply MOQ
  selected quantities for feasibility and totals.
- **SX-6 / #473** Project Sourcing BOM coverage now keeps TanStack Query
  display data warm for instant remounts and shows a non-blocking background
  refresh hint instead of a skeleton during refetches.
- **SX-5 / #472** Project Sourcing coverage now shows lowest-price and
  fewest-distributor combination cards above the per-distributor matrix.
- **SX-3 / #470** Project Sourcing BOM rows now open a TrustedParts distributor
  drill-down with availability text, price breaks, MOQ, packaging, RoHS data, and
  distributor links.
- **SX-4 / #471** Project Sourcing capacity now separates total BOM cost
  from the short-quantity price to pay, with `est_purchase_cost` retained as
  a deprecated alias.
- **SX-1 / #468** Project Sourcing now splits BOM lifecycle,
  supply-chain, and RoHS details into dedicated columns, hides the crowded
  lead-time column by default, and colours TrustedParts Low/Medium/High
  lifecycle risk text.
- **SX-2 / #469** Project Sourcing now requests the workspace currency for BOM
  coverage and exposes converted BOM offer display prices with top-level FX status.
- **TPS-5 / #452** Project Sourcing BOM rows and the Sourcing Risk report now
  flag TrustedParts lifecycle-risk text, supply-chain-risk text, tariff
  exposure, and EU RoHS non-compliance from the TPS-4 gap fields.
- **TPS-10 / #457** Workspace sourcing settings can now store an optional
  TrustedParts `LanguageCode` for specification translations.
- **TPS-4 / #451** TrustedParts gap-field parsing now surfaces lifecycle
  risk, supply-chain risk, tariff status, manufacturer id, specifications,
  distributor id, RoHS compliance, availability text, quantity multiple,
  formatted price amount, price text, TP current date, and TP response time
  in sourcing DTOs and route responses.
- **TPS-2 / #449** TrustedParts responses are now validated through the
  generated Inventory API v2 models before app DTO mapping; auth moved to the
  `X-Api-Key` header, deprecated `CompanyId` is no longer sent, and TP
  `ErrorMessage` bodies now surface as upstream errors instead of empty results.
- **FB-007 / #437** Active sourcing lists now backfill saved workspace
  sourcing defaults: `active_distributors` is unioned with preferred
  distributors, and saved country/currency values are appended when missing.
  Project Sourcing also defaults distributor filters to the saved/active
  intersection before falling back to the first active distributor.
- **FB-003c / #412** Sourcing capacity now prices the requested build
  quantity when after-purchase capacity floors to zero, fixing missing
  `est_purchase_cost` values at low build quantities.
- **FB-003d / #413** Project Sourcing BOM rows now render the per-row
  lead time returned by the Source-BOM response.

## 2026-05 — security follow-ups

- **SEC2-013 / #72** Invitation accept flow switched to constant-time
  HMAC comparison.  Previously the accept endpoint queried
  `WHERE token_hash = $digest` — a timing oracle because SQL string
  equality is not constant-time.  Fix: `token_hmac` column added to
  `workspace_invitations` (migration 0021, HMAC-SHA-256 keyed on
  `SESSION_SECRET`).  Accept now looks up by `id` (PK, no timing
  oracle) then calls `hmac.compare_digest(hmac_of_supplied, row.token_hmac)`.
  Token returned by the create endpoint is now a composite
  `"{id}:{plaintext}"` string so the frontend passes the PK opaquely.
  **Operator note:** existing pending invitations are invalidated by
  this migration (plaintexts were never stored, so `token_hmac` cannot
  be backfilled).  Revoke and re-issue any outstanding invitations
  after deploying.

## 2026-05 — teardown follow-ups

- **DB-009 / #100** Corrected the `Revision ID:` docstring header in
  `0001_initial.py` (was `2a3353f8b5fe`) and
  `0005_workspace_invitations.py` (was `24ac5d07a692`) to match the
  canonical `revision = '0001'` / `'0005'` constants Alembic actually
  reads. Comment-only edit; `alembic upgrade head` is unchanged. Now
  `git grep` and `alembic show <id>` agree.

## 2026-05 — security remediation (PRs #1 – #9)

Bulk close-out of the 2026-04-30 review (`review-2026-04-30/`,
22 CRITICAL + 38 HIGH findings). PR numbers and merge order:

### Workspace isolation (Tier A)
- **#1 / #2** Cross-workspace FK leaks closed across attachments,
  projects, custom_fields, tags, stock, builds, and `parts.default_storage_location_id`. New shared `assert_in_workspace` /
  `assert_polymorphic_in_workspace` helper in `app/api/_helpers.py` —
  one canonical replacement for the `db.get(Model, id) + manual
  workspace_id check` pattern. `CustomFieldIn.source` dropped from
  the schema (was client-controllable; would let callers forge
  `source='provider'` rows).

### Hardening batch (Tier B)
- **#3** Workspace cookie hardened (httponly + secure-in-prod +
  samesite=lax). Backend container runs as `appuser` uid 1000
  (gosu + idempotent /data chown on boot). `.dockerignore` at repo
  root and `web/` drops build context from 263 MB to ~10 MB and
  stops shipping `.env` into the daemon. `web/Dockerfile.prod` now
  strips `*.map` from the served image (Vite's "hidden" sourcemaps
  go to Sentry only). `/api/docs` / `/redoc` / `/openapi.json`
  disabled in prod. Sentry `before_send` scrubs request body on
  workspace settings PATCH/switch and strips Cookie /
  Authorization / X-Workspace-Id headers — frontend has the
  matching `beforeSend`. All GitHub Actions SHA-pinned with
  `permissions: contents: read` at workflow scope and
  `environment: production` on the deploy job.

### Tier C / D — concrete CRITs
- **#4** Attachment XSS hardening: MIME allow-list (PNG/JPEG/WebP/PDF;
  SVG explicitly excluded), magic-byte sniff defeats `evil.html as
  image/png`, declared-vs-actual MIME mismatch rejects, filename
  sanitised to `[A-Za-z0-9._-]{1,80}` with extension derived from
  validated MIME, `Content-Disposition: attachment` always forced
  on download. New `MAX_UPLOAD_BYTES` config (default 10 MiB);
  upload reads at most `MAX + 1` and 413s the rest. Legacy
  pre-allow-list attachments fall back to `application/octet-stream`
  on download.
- **#5** `/api/sentry-tunnel` rate-limited (`60/min/IP`) and
  body-capped via streaming read (`SENTRY_TUNNEL_MAX_BYTES` default
  200 KiB) — was an open ingress that anyone could pump bytes
  through. DSN allow-list preserved.
- **#6** `bulk_import_from_scan` per-row savepoints. Each row's
  writes wrap in `with db.begin_nested():`; an exception inside
  rolls back only that row. Outer transaction commits surviving
  savepoints. New `row_failed` outcome in the per-row response.
  Provider-call exceptions now `sentry_sdk.capture_exception` —
  preserves row-resilience, makes ops aware.
- **#7** `default_storage_mandatory` bypass closed — predicate
  short-circuited on `storage is None`; now rejects both
  "wrong storage" and "no storage at all" when the part requires
  it.
- **#8** Build consume aggregates demand per `(part, lot, storage)`
  before the per-line check. Two BOM entries claiming 60 each of
  the same 100-piece reel now fail with `have 100, want 120`
  before any `-60` row is written.

### Tooling additions
- `CLAUDE.md` at repo root pins the project's hard invariants
  (append-only ledger, code-enforced workspace isolation, response
  envelope shape, content-addressed asset URLs, `bag_signature`,
  prod-deploy footguns).
- `.claude/` adds project-scoped Claude Code config: hooks for
  pre-edit alembic-migration guard + post-edit pytest-collect +
  end-of-turn `tsc -b`; subagent contracts for the
  `workspace-isolation-checker` and `alembic-migration-reviewer`
  reviewer flows; `settings.json` wires it all to the lifecycle
  events.

### Test footprint
- 224 backend tests passing (was 151 at the start of the
  remediation). Major additions: workspace-isolation matrix across
  every router, attachment allow-list / size-cap / sanitization,
  Sentry-tunnel rate-limit + body-cap, `default_storage_mandatory`
  bypass regression, build-consume aggregation regression,
  bulk-import savepoint regression, security-hardening cookie +
  Sentry-scrubber pins.

## Beyond Phase 10 — production deployment, observability, scan-to-import

### Production live at `parts.matescb.cz`
- VPS-hosted docker-compose stack behind the host's existing Apache 2.4
  + certbot. New apps follow the same pattern (`deploy/parts.matescb.cz.conf`)
  as siblings on the host. Web container's nginx handles `/api/*` →
  backend internally so Apache only ProxyPasses one host port.
- GitHub Actions CI: `backend-tests` (pytest + postgres service container),
  `web-build` (npm ci + vitest + tsc + vite build), `deploy` (SSH to VPS,
  `git reset --hard` + `docker compose up -d --build`). Auto-deploys every
  push to `main` after green tests.
- Nightly `deploy/backup.sh` — pg_dump + uploads tar to `/srv/backups/`
  with 30-day retention.
- Session cookie marked `Secure` when `APP_ENV=prod`; auth `/login` and
  `/signup` rate-limited via slowapi (10/min/IP and 5/hour/IP). uvicorn
  runs `--workers 1` so the in-process bucket store is global.

### Observability — Sentry on both runtimes
- Backend (`sentry-sdk[fastapi]`) and frontend (`@sentry/react`) wired
  via env-driven DSNs. Frontend init lives in a sidecar `instrument.ts`
  imported first per the official sentry-react-sdk skill; React Router
  v6 hooks-based browser-tracing integration, Session Replay with
  `maskAllText` + `blockAllMedia`.
- Same-origin `/api/sentry-tunnel` forwards envelopes through our backend
  so ad-blockers (uBlock, Brave Shields, Pi-hole) don't drop events with
  `ERR_BLOCKED_BY_CLIENT`. Allow-list pinned to the configured
  `SENTRY_DSN` + `VITE_SENTRY_DSN` so it can't be abused as an open
  forwarder.
- `sentryVitePlugin` uploads hidden source maps at build time + tags
  every release with the deploy's git SHA. Sentry groups issues per
  release and auto-resolves them when the next release deploys.

### Provider expansion — Mouser then DigiKey
- Mouser `ProductAttributes` → `specs[]` + image_url persisted as
  `custom_fields` with `source='provider'`. Description-mining picks
  the parametric values out of the prose (resistance, capacitance,
  package, tolerance, …). `Specs` tab on part detail; provider
  source attribution + manual override + refresh-from-provider
  (non-destructive reconciliation).
- DigiKey Product Information V4 alongside Mouser. 2-legged OAuth
  (`client_id` + `client_secret` — second workspace credential column
  in alembic 0009). ProductDetails first; on 404 falls back to keyword
  search (handles distributor-side MPN normalisation, e.g. Molex
  `98266-0897` indexed as `0982660897`). One-shot 401 retry on token
  rotation. DigiKey's `Parameters[]` reliably populates, so most
  parts come back with a real parametric table.
- Workspace settings page picks the provider + stores its credentials.
  Mouser's "Invalid unique identifier" key-rejection is translated to
  an actionable "Re-paste a valid key in Settings…" message.

### Scan-to-import bulk flow
- New `/parts/scan-import` route: scan a stack of bags, see each
  provider lookup land in real time, then import them in one go.
- MIL-STD-130N / ANSI MH10.8.2 bag-code parser (`web/src/lib/bagCode.ts`)
  extracts MPN (1P), quantity (Q), date code (10D/9D), lot (1T),
  serial (1S), order/PO/invoice references (K/1K/14K/11K),
  manufacturer (1V). Three passes — real separators, inline-DI regex,
  plain-MPN fallback for 1D barcodes. Normalises ZXing's printable
  Control-Pictures block (U+241C–U+241F, U+2404, U+2420) back to ASCII
  control chars before parsing.
- Bag traceability persists: `lot_name` (synthesised "Lot X · DC Y")
  creates a Lot row, order/invoice refs become the `stock_entry`
  comment so a physical bag traces back to its source PO months
  later. Scanned quantity always lands on-hand even without a
  storage location.
- Vitest pins down every parser regression we've shipped a fix for.

### Switchable scanner backend (alembic 0010)
- Workspace setting picks `zxing` (royalty-free default) or `scandit`
  (opt-in, requires a workspace-scoped license key). `Scanner.tsx` is
  a thin lazy-import dispatcher; both backends conform to one props
  contract so call sites don't change.
- ZXing-C++ wasm copied from `node_modules` to `public/zxing/` at
  build time so we serve it from our own origin (not the package's
  default jsDelivr CDN). `Cache-Control: public, immutable` on the
  wasm route.
- Camera picker (multi-camera phones) + zoom slider. Hardware mode
  via `track.applyConstraints({ advanced: [{ zoom }] })` when
  available; digital fallback (centre-cropped frame fed to the decoder
  at native resolution + CSS `transform: scale()` on the preview)
  for cameras that don't expose hardware zoom — PC webcams, Firefox.
  Audible click + haptic vibration on each successful read.
  Permission-denied UX with a "Try again" button instead of cryptic
  "Camera API unavailable".
- `/parts/scan` was a single-MPN-lookup page; consolidated into
  `/parts/scan-import` (its duplicate-detection path subsumes the
  lookup case). Old route redirects.

### Engineering hygiene
- Pydantic v1 `class Config:` blocks → `ConfigDict`. `httpx` promoted
  to a runtime dependency (was dev-only; broke first lookup-mpn after
  the prod image was built without `[dev]`).
- Lazy-routed orders/builds/reports/projects/settings — main bundle
  drops from 487 KB → 423 KB. `@sentry/react` carved into its own
  `manualChunks` split so it caches independently.
- vitest + bagCode regression suite added to CI.

## Phase 10 — RBAC + workspace invitations
- Roles enforced (`owner | admin | member | viewer`); `require_role()`
  dependency factory.
- `workspace_invitations` table + token-based accept flow.
- Members & invitations UI in workspace settings; accept-invite UI on
  account page.
- Migration 0005.

## Phase 9 — Serial tracking
- `parts.serialized` boolean (migration 0004).
- `Workspace.serial_tracking_enabled` toggle now enforced on
  `add_stock` and `receive`: qty=1, `serial_number` required.
- Workspace settings UI editable; serial inputs surfaced on
  add-stock and order-receive forms.

## Phase 8 — Meta-parts & sub-assemblies
- CRUD for `PartMetaMember` rows.
- Build engine considers meta-part members the same way it considers
  registered substitutes — meta-part BOM lines now build correctly.
- `Members` tab on the part detail when `part_type='meta'`.

## Phase 7 — BOM import presets
- CRUD on `bom_import_presets`.
- Import wizard now has Save / Load / Manage preset controls.

## Phase 6 — Reports
- `/api/reports/low-stock`, `stock-value`, `bom-shortage`,
  `expiring-lots`.
- `/reports` page with sub-tabs; all CSV-exportable.

## Phase 5 — Builds & consume-from-BOM
- `builds` table (migration 0003).
- `shortage_analysis()` + `consume()` services; ledger rows tagged
  `build_consume` / `build_produce`; output sub-assembly lot when
  the project has `associated_subassembly_part_id`.
- `/builds` UI with auto-fill consumption planner.

## Phase 4 — Purchase orders
- `orders` and `order_entries` tables (migration 0002).
- Line-level receive flow → `source_type='purchase'` lots, ledger
  rows tagged `order_id` / `order_entry_id`.
- `/orders` UI with line editor + receive form.

## Phase 1–3 (initial commit)
- Auth + workspaces (argon2, cookie sessions, multi-tenant).
- Parts (CRUD, archive, scan, substitutes, meta-member table).
- Storage locations.
- Append-only stock ledger; lots with split / parent-lot.
- Projects, BOM CRUD, full CSV import wizard with mappable columns.
- Cross-cutting: attachments, custom fields, tags, global search.
- Migration 0001 (autogenerated; deferred FK on
  `projects.associated_subassembly_part_id` breaks the
  parts↔projects cycle).
