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
| `fw_flashed` | `fw_version`, `fw_image_sha256` | `/events` |
| `moved` | `storage_location_id` or `place_id`; refused while contained | `/move`, `/events` |
| `installed` | `parent_unit_id`; location cleared; cycle check | `/install`, `/events` |
| `removed` | parent cleared; optional storage / place | `/remove`, `/events` |
| `test_result`, `modification`, `note` | none | `/events` |
| `identifier_added` | none (identifier row written alongside) | `/identifiers` |
| `secret_added` | none | secrets endpoint (follow-up) |

`record_event` (`backend/app/domain/units/service.py`) is the only writer of
the cached columns. `replay` rebuilds them from the log;
`backend/tests/test_units.py::test_cache_equals_replayed_log_after_a_lifetime`
pins cache == replay, and
`test_only_record_event_writes_cached_columns` pins the single writer.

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
