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

**Errors** — `409 unit.conflict` (moving a contained unit, installing an
installed one, child not in this parent), `409 unit.containment_cycle`,
`409 unit.identifier_taken` (`unit_id` of the holder), `409
unit.stock_rule`, `404 unit.not_found` / `storage.not_found` /
`place.not_found`.

- Source: `backend/app/api/routes/units.py`
- Service: `backend/app/domain/units/service.py`

## Intake: label the boards of a lot

### `GET /api/lots/{lot_id}/units`

The lot's units (ordered by creation) and the running count:

```json
{ "lot_id": "…", "summary": {"on_hand": 3, "units_in_stock": 2, "units_total": 3, "available": 1},
  "units": [{ "id": "…", "code": "7K2M9QX4", "state": "received", … }] }
```

`available` = `floor(on_hand)` − `units_in_stock`, never below 0.

### `POST /api/lots/{lot_id}/units` — `201`

| Field | Type | Required | Notes |
|---|---|---|---|
| `codes` | string[] (1–500) | yes | scanned label codes; normalised like `/api/codes/{code}` |
| `kind` | unit kind | no | default `board` |
| `state` | unit state | no | default `received` |
| `hw_revision`, `note` | string | no | copied to every unit |
| `storage_location_id` | uuid | no | default: the lot's bin when all its stock is in one |
| `occurred_at`, `station`, `comment` | | no | as on every event-writing request |

Creates one unit per new code with `part_id` and `source_lot_id` from the
lot, `source_build_id` from a build output lot and `source_order_entry_id`
from a purchase lot's `receive` row. A unit from a serialized part's lot
gets the lot's `serial_number` as a `vendor_serial` identifier. No ledger
row is written. `idempotency_key` is not accepted: a code already bound to
a unit of this lot is returned under `existing` and creates nothing, so
re-posting the same list is safe.

Response: `{ lot_id, created: [unit…], existing: [unit…], summary }`. One
`unit.intake` audit row (comment `lot=… count=… kind=…`, no codes) when
anything was created.

**Errors** — `409 unit.intake_exceeds_lot` (`requested`, `available`),
`409 unit.code_taken` (`taken`: codes bound to anything else), `422
unit.invalid` (`duplicates` in the request, or a code that is not
Crockford base32), `404 lot.not_found` / `storage.not_found`.

The same cap applies to `POST /api/units` with a `source_lot_id` when the
unit is created in the owner's stock.

- Source: `backend/app/api/routes/lot_units.py`
- Service: `backend/app/domain/units/intake.py`
