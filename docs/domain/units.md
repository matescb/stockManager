# Units

Audience: engineer

Individually tracked physical items (boards, devices, modems, SIMs) and the places they go. Decisions: [ADR-0038](../adr/0038-units-tracked-items.md). Routes: [units API](../api/units.md).

## Entities

| Table | What | Key constraints |
|---|---|---|
| `places` | Customer, site, repair shop, other | `kind` CHECK; unique `(workspace_id, name)` among active (`uq_places_ws_name_active`); `parent_place_id` (a site under a customer), no self |
| `units` | One physical item | `kind` CHECK (board, device, module, sim, other); `state` CHECK; at most one of `storage_location_id`, `place_id`; a unit with `parent_unit_id` has neither |
| `unit_identifiers` | MCU UID, IMEI, ICCID, IMSI, MSISDN, MAC, EUI-64, vendor serial, other | unique `(workspace_id, kind, value)` |
| `unit_events` | The history, append-only | `seq` identity = replay order; unique `(workspace_id, idempotency_key)` when set |

All four carry `workspace_id` and a WS001 workspace trigger
(`backend/alembic/versions/0099_units_core.py`). Provenance columns
(`source_lot_id`, `source_order_entry_id`, `source_build_id`) are set at
creation and never change.

A unit's serial is its object code (`object_codes.entity_type = 'unit'`,
alembic 0100). `unit` is also a polymorphic parent
(`backend/app/domain/_polymorphic_cleanup.py`), so attachments, custom
fields and tags can hang off it.

## States

`received`, `assembled`, `flashed`, `tested`, `installed`, `deployed`,
`returned`, `repair`, `scrapped`. Any transition is allowed; nothing
changes state implicitly (an install does not set `installed`, a flash
does not set `flashed`). `scrapped` takes the unit out of the owner's
stock for the stock rule.

## Event log and cache

| Event kind | Cache change | Written by |
|---|---|---|
| `created` | all cached fields from the payload | `POST /api/units` |
| `state_changed` | `state = payload.to` (`from` recorded) | `/state`, `/events` |
| `fw_flashed` | `fw_version`, `fw_image_sha256` — unless `payload.result` is `fail` | `/events`, station `by-code/{code}/events`, MCP `record_unit_event` |
| `moved` | `storage_location_id` or `place_id`; refused while contained | `/move`, `/events` |
| `installed` | `parent_unit_id`; location cleared; cycle check | `/install`, `/events` |
| `removed` | parent cleared; optional storage / place | `/remove`, `/events` |
| `test_result`, `modification`, `note` | none | `/events` |
| `identifier_added` | none (identifier row written alongside) | `/identifiers`, station / MCP bench events |
| `secret_added` | none (payload `{kind, label}` only) | `POST …/secrets` |

`record_event` (`backend/app/domain/units/service.py`) is the only writer of
the cached columns. `replay` rebuilds them from the log;
`backend/tests/test_units.py::test_cache_equals_replayed_log_after_a_lifetime`
pins cache == replay, and
`test_only_record_event_writes_cached_columns` pins the single writer.

Bench payloads (`domain/units/payloads.py`) are validated for every door:
`fw_flashed` takes `fw_version`, `fw_image_sha256`, `tool`, `result`
(`ok` | `fail`); `test_result` takes `result` (`pass` | `fail`), `name`,
`summary` and an `attachment_id` that must be an attachment on the same unit.
Stations and agents post through `domain/units/station.py::record_bench_event`
([Units API: stations](../api/units.md#stations)).

## Whereabouts

`effective_whereabouts` walks `parent_unit_id` to the root (every hop
filtered by workspace, depth capped at 32) and returns the root's
`storage_location_id` / `place_id` plus the chain. A contained unit
cannot be moved on its own; remove it first.

## Stock rule

In the owner's stock = no parent, no place, state not `scrapped`. For a
unit with `source_lot_id`, the transition out writes one `unit_out` row of
-1 against the lot and the transition back one `unit_return` row of +1, via
`backend/app/domain/stock/service.py`. The event stores the ledger row id
in `unit_events.stock_entry_id`. A lot with nothing left refuses the
transition with 409 `unit.stock_rule`. See [the ledger](ledger.md).

## Secrets

Alembic 0101; rules in [ADR-0038](../adr/0038-units-tracked-items.md#secrets-addendum-alembic-0101), routes in the [units API](../api/units.md#secrets).

| Table | What | Key constraints |
|---|---|---|
| `secret_recipients` | An age public key (one per YubiKey) | `age_recipient LIKE 'age1%'`; unique `(workspace_id, age_recipient)` among active; archived, never deleted |
| `unit_secrets` | One version of one secret: age ciphertext | `kind` CHECK; armour-header and `octet_length ≤ 65536` CHECKs; one current row per `(workspace_id, unit_id, kind, label)` (`uq_unit_secrets_current`, `WHERE superseded_at IS NULL`); content columns immutable (`unit_secrets_immutable` trigger) |
| `unit_secret_recipients` | Which recipients a version was encrypted to | PK `(secret_id, recipient_id)`; recipient FK NO ACTION (archive instead) |

`unit_secrets` and `unit_secret_recipients` carry WS001 workspace triggers
(`backend/alembic/versions/0101_unit_secrets.py`). A unit's secrets go
with the unit on hard delete (CASCADE, like its events).

`UnitSecret.ciphertext` is a deferred column
(`backend/app/domain/units/secret_models.py:89`): metadata queries never
load it, and only `secrets.py::fetch_ciphertext` undefers it.
`backend/tests/test_unit_secrets.py::test_only_the_secrets_modules_touch_the_ciphertext_attribute`
fails if any other module reads `.ciphertext`.
## ABCL — as-built configuration list

The ABCL of a unit is a READ: the unit, then every unit contained in it,
depth-first. Siblings sort by (`kind`, part name, serial, id), so the same
tree always gives the same list. Per item it carries part name / MPN /
manufacturer, kind, `hw_revision`, serial (object code), identifiers,
firmware version and image hash, state, the `modification` events
(`payload.text`, else `description` / `summary` / `comment`) with who and
when, and `installed_since` (the last `installed` event). Built by
`backend/app/domain/units/abcl.py::build`.

Secrets never appear: an item has `secrets_count` (its `secret_added`
events) and nothing else about them.

### Snapshots

`unit_abcl_snapshots` (alembic 0102) freezes a built ABCL as `content`
with `version` 1..n per unit, `reason`, `created_by`, `created_at`.
Immutable the way `unit_events` is: a trigger refuses every UPDATE and
every DELETE except the cascade from the unit or workspace. Versions are
assigned under a `FOR UPDATE` lock on the unit, backed by
`UNIQUE (unit_id, version)`.

A snapshot is taken explicitly (`POST /api/units/{id}/abcl/snapshots`).
Moving a unit to a `customer` or `site` place answers
`abcl_snapshot_suggested: true` so the client can offer one — shipping is
when the as-built list should be frozen.

### Diff

`abcl.diff(old, new)` is pure: items match by `unit_id`; `added`,
`removed`, `changed` (field → {from, to}) and `fw_changes` (firmware
version / hash, flat). Either side is a snapshot or the live tree. API:
[units — ABCL](../api/units.md#abcl--as-built-configuration-list).
## Intake

Boards arrive as a lot (order receive or build output). Labelling them —
`POST /api/lots/{lot_id}/units`, `backend/app/domain/units/intake.py:142`
— creates one unit per scanned pre-printed code, each through
`create_unit` and therefore `record_event`. It writes no ledger row; the
units stay counted by their lot.

The cap is `require_lot_capacity`
(`backend/app/domain/units/service.py:575`): the lot's on-hand quantity
minus the lot's units still in the owner's stock. A unit that already left
stock took its 1 off the on-hand figure, so it is not subtracted again. The
check runs under the per-(workspace, part) stock lock, and `create_unit`
applies it too, wherever the new unit starts (in stock, at a place, in a
parent, scrapped), so `POST /api/units` with a `source_lot_id` cannot
exceed it either. Adjusting a lot's count down
after labelling can still leave more units than pieces; the stock rule
then refuses the next transition out of stock with `unit.stock_rule`.

Codes go through `assign_code_to_unit` (`backend/app/domain/units/service.py`):
each scanned code must be a pre-printed blank sticker of this workspace —
an unassigned `object_codes` row minted by `POST /api/codes/blank`
(alembic 0097) — and is ASSIGNED to the new unit through
`codes.service.assign`. A code bound to anything else is `409
unit.code_taken`; one never minted here is `422 unit.code_unknown`.
Scanning a blank board sticker's QR (`/c/{code}`) offers the same
binding for one board ("this is a new board": pick the lot or the part).

### Recommended setup for JLCPCB and hand-finished boards

- One part per board revision AND assembly level: `CTRL r2 bare`,
  `CTRL r2 JLC-assembled`, `CTRL r2 finished`. `hw_revision` on the unit
  repeats the revision for search; the part is what it is.
- A JLCPCB order is an ordinary purchase order whose line part is the
  board part (bare or assembled). Receiving it creates a lot; label the
  boards from the order page or the lot's Units tab.
- Hand-finishing is an in-house build: a project whose BOM consumes the
  JLC-assembled board part (plus the hand-fitted parts) and whose
  sub-assembly part is the finished board part. The build output lot is
  labelled like any other.
- A unit keeps its identity through hand-finishing by a state change
  (`assembled`), not by being labelled again. Label the boards where
  their identity should start:
  - **From the build output lot** (works cleanly today): the finished
    boards are labelled once, state `assembled`; the JLC stage is counted
    by its lot only.
  - **From the JLC lot** (identity from arrival): the build that
    hand-finishes them consumes the JLC lot through the ledger, which
    leaves that lot with fewer pieces than its labelled units in stock;
    the first such unit to leave stock afterwards is refused with
    `unit.stock_rule`. Moving a unit from the consumed lot to the output
    lot (and to the finished part) needs a new event kind that rewrites
    `source_lot_id` / `part_id`; it does not exist yet. TODO(verify):
    owner decision on that event before recommending this route.

### Serialized lots (phase 9)

With `workspaces.serial_tracking_enabled` and `parts.serialized`, every
receive or add makes a lot of quantity 1 with `lots.serial_number` (the
vendor's serial). Such a lot yields at most one unit, and that unit gets
`serial_number` as a `vendor_serial` identifier. The unit's serial is
still its object code. Nothing about serialized lots changes: units are
an extra layer on top of a lot, never a replacement for it.
