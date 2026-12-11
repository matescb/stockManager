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
(`payload.fw_version`, optional `fw_image_sha256`, `tool`, `result` `ok` \|
`fail`), `test_result` (`payload.result` `pass` \| `fail`, `name`, optional
`summary`, `attachment_id`),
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

## Stations

A flashing or test bench addresses a unit by the code on its label. Mint it a
`station`-scoped token (`POST /api/tokens` with `"scope": "station"`, from the
app — token routes refuse tokens). That token can call exactly the three routes
below and nothing else in the API or MCP (`403 auth.token_scope`;
[tokens](./tokens.md#scope)). Full tokens and the session may call them too.

### `GET /api/units/by-code/{code}`

As above: the unit, identifiers, children, effective whereabouts.

### `POST /api/units/by-code/{code}/events` — `201`

| Field | Type | Required | Notes |
|---|---|---|---|
| `kind` | `fw_flashed` \| `test_result` \| `state_changed` \| `identifier_added` \| `note` | yes | other kinds `422` |
| `payload` | object | yes | per kind, below |
| `idempotency_key` | string ≤200 | **yes** | a retry with the same key returns the first event, `replayed: true`, and writes nothing |
| `occurred_at` | ISO datetime with offset | no | within 7 days before and 5 minutes after the server clock, else `422` |
| `station` | string ≤100 | no | defaults to the station token's label |
| `comment` | string ≤2000 | no | stored in the payload |

| `kind` | `payload` |
|---|---|
| `fw_flashed` | `fw_version` (required), `fw_image_sha256` (64 hex), `tool`, `result` `ok` \| `fail` (default `ok`). A failed flash is recorded and leaves the cached firmware unchanged. |
| `test_result` | `result` `pass` \| `fail`, `name` (required), `summary`, `attachment_id` (an attachment on this unit) |
| `state_changed` | `to`: a unit state |
| `identifier_added` | `kind` (identifier kind), `value`; also writes the `unit_identifiers` row (`409 unit.identifier_taken` if another unit holds it) |
| `note` | free-form |

The same rules hold on `POST /api/units/{id}/events` and the MCP
`record_unit_event` tool (`domain/units/payloads.py`, `domain/units/station.py`).
Response `{ event, replayed }`; audit `unit.event_recorded` (`kind=…`).

### `POST /api/units/by-code/{code}/attachments` — `201`

Multipart `file` (PDF, PNG, JPEG or WebP; the attachments size cap and
magic-byte check apply) and optional `file_type` (default `test_report`).
Returns `{ id, unit_id, file_name, file_type, mime_type, size_bytes }`; pass `id`
as a `test_result`'s `attachment_id`. Audit `unit.attachment_added`.

### Example: curl

```bash
curl -sS -X POST "https://parts.example.com/api/units/by-code/7K3QM2/events" \
  -H "Authorization: Bearer $STATION_TOKEN" -H "Content-Type: application/json" \
  -d '{"kind": "fw_flashed", "idempotency_key": "flash-7K3QM2-20261211T101500Z",
       "payload": {"fw_version": "2.1.0", "fw_image_sha256": "<64 hex>",
                   "tool": "nrfjprog 10.24", "result": "ok"}}'
```

### Example: a flashing script (Python)

```python
import hashlib, os, subprocess, sys, uuid
import requests

API = "https://parts.example.com/api"
S = requests.Session()
S.headers["Authorization"] = f"Bearer {os.environ['STATION_TOKEN']}"

def flash(code: str, image: str, version: str) -> None:
    unit = S.get(f"{API}/units/by-code/{code}", timeout=10).json()["data"]
    sha = hashlib.sha256(open(image, "rb").read()).hexdigest()
    ok = subprocess.run(["nrfjprog", "--program", image, "--chiperase",
                         "--verify", "--reset"]).returncode == 0
    key = f"flash-{unit['id']}-{uuid.uuid4()}"  # one key per attempt; reuse on retry
    body = {"kind": "fw_flashed", "idempotency_key": key,
            "payload": {"fw_version": version, "fw_image_sha256": sha,
                        "tool": "nrfjprog", "result": "ok" if ok else "fail"}}
    for _ in range(3):  # a retried report is never recorded twice
        r = S.post(f"{API}/units/by-code/{code}/events", json=body, timeout=10)
        if r.status_code < 500:
            break
    r.raise_for_status()

if __name__ == "__main__":
    flash(sys.argv[1], sys.argv[2], sys.argv[3])
```

- Source: `backend/app/api/routes/units.py`, `backend/app/api/routes/units_station.py`
- Service: `backend/app/domain/units/service.py`, `backend/app/domain/units/station.py`
