# Units and places API

Audience: engineer

`/api/units` (individually tracked items) and `/api/places` (customers, sites, repair shops). Model and rules: [units domain](../domain/units.md), [ADR-0038](../adr/0038-units-tracked-items.md).

## Conventions

See [API conventions](./README.md) for envelope, errors, pagination. All
routes are workspace-scoped and member-gated; an id from another
workspace is 404. Every mutation writes one `audit_log` row
(`target_type` `unit` or `place`); an idempotent replay writes none.

Event-writing requests (`POST /api/units`, `/events`, `/move`, `/state`,
`/install`, `/remove`, `/identifiers`) also accept:

| Field | Type | Notes |
|---|---|---|
| `occurred_at` | ISO datetime | defaults to now; does not affect replay order |
| `station` | string ≤100 | e.g. `flash-1` |
| `idempotency_key` | string ≤200 | unique per workspace; a repeat returns the first result with `replayed: true` |
| `comment` | string ≤2000 | stored in the event payload |

The actor is the session user; with an API token, `actor_token_id` is
recorded too.

## Places

### `GET /api/places`

Query: `archived` (bool), `kind`, `q` (name/note), `limit` (≤1000).

### `POST /api/places` — `201`

| Field | Type | Required | Notes |
|---|---|---|---|
| `name` | string | yes | unique among active places |
| `kind` | `customer` \| `site` \| `repair` \| `other` | yes | |
| `parent_place_id` | uuid | no | no cycles |
| `note` | string | no | |

**Errors** — `409 place.name_taken`, `409 place.invalid_parent`, `404 place.not_found`.

### `GET /api/places/{id}`, `PATCH /api/places/{id}`, `POST /api/places/{id}/archive`, `POST /api/places/{id}/restore`

Restore is `409 place.name_taken` when an active place holds the name.

- Source: `backend/app/api/routes/places.py`

## Units

### `GET /api/units`

Query: `state`, `kind`, `part_id`, `place_id`, `storage_location_id`,
`parent_unit_id`, `q` (exact code, identifier value, hw revision, note,
firmware version), `archived`, `limit` (≤1000). Each row carries `code`.

### `POST /api/units` — `201`

| Field | Type | Required | Notes |
|---|---|---|---|
| `part_id` | uuid | yes | |
| `kind` | `board` \| `device` \| `module` \| `sim` \| `other` | yes | |
| `state` | unit state | no | default `received` |
| `code` | string | no | the pre-printed label's code; minted when omitted |
| `source_lot_id` | uuid | no | lot must hold `part_id` |
| `source_order_entry_id`, `source_build_id` | uuid | no | provenance |
| `storage_location_id` \| `place_id` \| `parent_unit_id` | uuid | no | at most one |
| `hw_revision`, `fw_version`, `fw_image_sha256`, `note` | string | no | |

Response: the unit detail (below) plus `replayed`.

**Errors** — `409 unit.code_taken`, `409 unit.stock_rule` (created outside
stock from an empty lot), `422 unit.invalid`, `404` for any foreign id.

### `GET /api/units/{id}`, `GET /api/units/by-code/{code}`

```json
{ "id": "…", "code": "7K2M9QX4", "state": "deployed", "parent_unit_id": null,
  "identifiers": [{"kind": "imei", "value": "…"}], "children": […],
  "effective_whereabouts": {"storage_location_id": null, "place_id": "…", "via_parent_unit_ids": []} }
```

`by-code` normalises the code like `/api/codes/{code}`; a code for
another entity type is 404.

### `PATCH /api/units/{id}`

`note`, `hw_revision` only. State, firmware and whereabouts change only
through events.

### `GET /api/units/{id}/events`

Ordered by `seq`. Each event: `kind`, `payload`, `occurred_at`,
`recorded_at`, `actor_user_id`, `actor_token_id`, `station`,
`idempotency_key`, `stock_entry_id`.

### `POST /api/units/{id}/events` — `201`

`kind`: `state_changed` (`payload.to`), `fw_flashed`
(`payload.fw_version`, optional `fw_image_sha256`), `test_result`,
`modification`, `moved`, `installed` (`payload.parent_unit_id`),
`removed`, `note`. `created`, `identifier_added` and `secret_added` are
not postable here.

### Convenience posts (all go through `record_event`)

| Route | Body | Event (on) |
|---|---|---|
| `POST /api/units/{id}/move` | exactly one of `storage_location_id`, `place_id` | `moved` |
| `POST /api/units/{id}/state` | `state` | `state_changed` |
| `POST /api/units/{id}/install` | `child_unit_id` | `installed` (child) |
| `POST /api/units/{id}/remove` | `child_unit_id`, optional `storage_location_id` \| `place_id` | `removed` (child) |
| `POST /api/units/{id}/identifiers` — `201` | `kind`, `value` | `identifier_added` |

Response: `{ event, replayed }` (identifiers: `{ id, kind, value, replayed }`).
`/move` also returns `abcl_snapshot_suggested: true` when the target place
is a `customer` or `site` — the client should offer to take an ABCL
snapshot (nothing is taken automatically).

**Errors** — `409 unit.conflict` (moving a contained unit, installing an
installed one, child not in this parent), `409 unit.containment_cycle`,
`409 unit.identifier_taken` (`unit_id` of the holder), `409
unit.stock_rule`, `404 unit.not_found` / `storage.not_found` /
`place.not_found`.

- Source: `backend/app/api/routes/units.py`
- Service: `backend/app/domain/units/service.py`

## ABCL — as-built configuration list

The unit and everything installed in it, recursively. Built by
`backend/app/domain/units/abcl.py`; the model is in
[units — ABCL](../domain/units.md#abcl--as-built-configuration-list).

### `GET /api/units/{id}/abcl` · `GET /api/units/by-code/{code}/abcl`

Envelope `data`: `{ header, items }`.

- `header`: `unit_id`, `serial`, `kind`, `part` {`id`, `name`, `mpn`,
  `manufacturer`}, `generated_at`, `generated_by` {`user_id`, `name`},
  `item_count`.
- `items`: depth-first, the unit first (`depth` 0). Each item:
  `unit_id`, `parent_unit_id` (null on the root), `depth`, `serial`,
  `kind`, `part`, `hw_revision`, `state`, `fw_version`,
  `fw_image_sha256`, `identifiers` [{`kind`, `value`}] sorted,
  `modifications` [{`occurred_at`, `text`, `by` {`user_id`, `name`,
  `token_id`, `station`}}] in log order, `installed_since` (the last
  `installed` event; null on the root) and `secrets_count`.

`?format=csv` or `?format=json` returns a file download
(`Content-Disposition: attachment; filename="abcl-<serial>.csv"`)
instead of the envelope. Any other `format` is 422.

### `POST /api/units/{id}/abcl/snapshots` — `201`

Body: `{ "reason": string ≤500 | null }`. Freezes the live ABCL as the
next `version` (1..n per unit). Returns the snapshot with `content`.
Audit: `unit.abcl_snapshot_taken`, comment `version=N`.

### `GET /api/units/{id}/abcl/snapshots`

Newest first: `id`, `version`, `reason`, `created_at`, `created_by`,
`item_count` (no `content`).

### `GET /api/units/{id}/abcl/snapshots/{version}`

The snapshot with `content`; `?format=csv|json` downloads the frozen
document (`abcl-<serial>-vN.csv`). `404 unit.abcl_snapshot_not_found`.

### `GET /api/units/{id}/abcl/diff?from=<v|live>&to=<v|live>`

`to` defaults to `live`. Returns `from` / `to` descriptors (`live`,
`version`, `created_at`, `reason`) plus:

| Key | Content |
|---|---|
| `added` | items in `to` only: `unit_id`, `serial`, `kind`, `part_name`, `parent_unit_id`, `depth` |
| `removed` | items in `from` only, same shape |
| `changed` | `{ unit_id, serial, changes: { field: { from, to } } }` over `parent_unit_id`, `depth`, `kind`, `part`, `serial`, `hw_revision`, `state`, `fw_version`, `fw_image_sha256`, `identifiers`, `modifications`, `secrets_count` |
| `fw_changes` | `{ unit_id, serial, from: {fw_version, fw_image_sha256}, to: {…} }` |

Items match by `unit_id`. `422 unit.invalid` for a `from`/`to` that is
neither an integer nor `live`; `404 unit.abcl_snapshot_not_found`.

- Source: `backend/app/api/routes/unit_abcl.py`
- Service: `backend/app/domain/units/abcl.py`
- MCP: `get_unit_abcl` ([MCP](mcp.md))
