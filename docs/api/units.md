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

## Secrets

Age ciphertext the server stores and cannot read (alembic 0101, [ADR-0038](../adr/0038-units-tracked-items.md#secrets-addendum-alembic-0101)). The `sm-unit` CLI encrypts and decrypts on the owner's machine; operations: [unit-secrets runbook](../runbooks/unit-secrets.md), server side: [unit-secrets-server runbook](../runbooks/unit-secrets-server.md).

Source: `backend/app/api/routes/unit_secrets.py`, service `backend/app/domain/units/secrets.py`.

### Roles

| Route | Role |
|---|---|
| `GET /api/secret-recipients`, `GET …/secrets` (metadata) | member+ |
| `POST …/secrets` | member+ — flashing stations post keys with a member token |
| `POST /api/secret-recipients`, `DELETE /api/secret-recipients/{id}` | owner/admin (`403 resource.insufficient_role`) |
| `GET …/secrets/{sid}/ciphertext` | owner/admin |

Ciphertext fetch is owner/admin because it is the only route that hands
out the encrypted key material, and an admin is who holds the YubiKeys.
A member who can write a key cannot read one back. API tokens work on
every route (the CLI uses one); the role is the token owner's.

### `GET /api/secret-recipients`

`?archived=false` (default) active only, `true` archived only. Row:
`{ id, name, age_recipient, added_by, created_at, archived_at }`.

### `POST /api/secret-recipients` — `201`

`{ name ≤200, age_recipient }`. `age_recipient` is an `age1…` bech32
public key (native X25519 or a plugin such as `age1yubikey1…`); the
checksum is verified and the value lowercased
(`backend/app/domain/units/secrets.py:74`). `422 secret_recipient.invalid`;
`409 secret_recipient.taken` (`existing_id`) when an active recipient of
this workspace already holds the string.

### `DELETE /api/secret-recipients/{id}`

Archives (never deletes): new secrets cannot name it; secrets already
encrypted to it keep it in their recipient list until `sm-unit rewrap`.
Returns the archived row. Idempotent.

### `POST /api/units/{id}/secrets`, `POST /api/units/by-code/{code}/secrets` — `201`

| Field | Type | Notes |
|---|---|---|
| `kind` | `mcu_key` \| `readout_key` \| `bootloader_key` \| `sim_pin` \| `sim_puk` \| `other` | |
| `label` | string ≤100 or `null` | `null` and `""` are the same label |
| `ciphertext` | string | ASCII-armoured age file: first line `-----BEGIN AGE ENCRYPTED FILE-----`, last `-----END AGE ENCRYPTED FILE-----`, base64 between; ≤ 64 KiB |
| `recipient_ids` | uuid[] | ≥ 2 distinct ACTIVE recipients of this workspace — the ones the client encrypted to (the server cannot check that) |
| `station` | string ≤100 | recorded on the `secret_added` event |

A secret with the same `(unit, kind, label)` as a current one supersedes
it: the old row stays, with `superseded_at` and `superseded_by_id` set.
Writes one `secret_added` unit event (payload `{kind, label}` only) and
one `unit_secret.added` audit row (comment `kind=…`). Response: the
metadata row below plus `superseded_id`.

**Errors** — `422 unit_secret.invalid` (not armoured age, non-ASCII, bad
kind), `413 unit_secret.too_large`, `422 unit_secret.recipients` (fewer
than two distinct, or an archived one), `404 secret_recipient.not_found`
(unknown or other workspace's id), `404 unit.not_found`. Error messages
never echo the submitted ciphertext.

### `GET /api/units/{id}/secrets`, `GET /api/units/by-code/{code}/secrets`

Every version, newest first. Metadata only — there is no ciphertext key:

`{ id, unit_id, kind, label, created_at, created_by, superseded_at, superseded_by_id, current, recipients: [{ id, name, age_recipient, archived }] }`

### `GET /api/units/{id}/secrets/{sid}/ciphertext`, `GET /api/units/by-code/{code}/secrets/{sid}/ciphertext`

`{ ciphertext }`, `Cache-Control: no-store`. The ONLY response that
carries ciphertext — unit detail, lists, events, exports, MCP tools and
audit comments never do (`backend/tests/test_unit_secrets.py::test_ciphertext_appears_in_no_other_response`).
Each fetch writes one `unit_secret.fetched` audit row (`target_ids`
`[secret, unit]`, comment `kind=…`) and no unit event. A superseded
version is still fetchable by id. `404 unit_secret.not_found` when the
secret is not this unit's.
