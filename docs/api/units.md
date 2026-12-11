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
| `code` | string | no | the pre-printed label's code — must be an unassigned blank code of this workspace (`POST /api/codes/blank`), which is assigned to the unit; minted when omitted |
| `source_lot_id` | uuid | no | lot must hold `part_id` |
| `source_order_entry_id`, `source_build_id` | uuid | no | provenance |
| `storage_location_id` \| `place_id` \| `parent_unit_id` | uuid | no | at most one |
| `hw_revision`, `fw_version`, `fw_image_sha256`, `note` | string | no | |

Response: the unit detail (below) plus `replayed`.

**Errors** — `409 unit.code_taken`, `422 unit.code_unknown` (not a blank sticker of this workspace), `409 unit.stock_rule` (created outside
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

## Secrets

Age ciphertext the server stores and cannot read (alembic 0101, [ADR-0038](../adr/0038-units-tracked-items.md#secrets-addendum-alembic-0101)). The `sm-unit` CLI encrypts and decrypts on the owner's machine; operations: [unit-secrets runbook](../runbooks/unit-secrets.md), server side: [unit-secrets-server runbook](../runbooks/unit-secrets-server.md).

Source: `backend/app/api/routes/unit_secrets.py`, service `backend/app/domain/units/secrets.py`.

### Roles

| Route | Role |
|---|---|
| `GET /api/secret-recipients`, `GET …/secrets` (metadata) | member+ |
| `POST …/secrets` | member+; by session or a `scope: secrets` token only |
| `POST /api/secret-recipients`, `DELETE /api/secret-recipients/{id}` | owner/admin (`403 resource.insufficient_role`), browser session only (`403 auth.token_no_token_management` for an API token) |
| `GET …/secrets/{sid}/ciphertext` | owner/admin; by session or a `scope: secrets` token only ([tokens](./tokens.md#scope)) |

Ciphertext fetch is owner/admin because it is the only route that hands
out the encrypted key material, and an admin is who holds the YubiKeys.
A member who can write a key cannot read one back. Of API tokens, only
one minted with `scope: secrets` (what the CLI holds) may store a secret
or fetch ciphertext; a `full` token gets `403 auth.token_scope` there and
can read metadata only. No token may add or archive recipients;
the role is the token owner's. The recipient list decides who every later
secret is encrypted to, so changing it is credential administration, like
minting a token: a leaked bench token must not be able to add its own key.
`sm-unit` also refuses to encrypt to a recipient missing from its local
trusted list (`tools/sm_unit/README.md`, "Trusted recipients").

### `GET /api/secret-recipients`

`?archived=false` (default) active only, `true` archived only. Row:
`{ id, name, age_recipient, added_by, created_at, archived_at }`.

### `POST /api/secret-recipients` — `201`

`{ name ≤200, age_recipient }`. `age_recipient` is an `age1…` bech32
public key (native X25519 or a plugin such as `age1yubikey1…`); the
checksum is verified and the value lowercased
(`backend/app/domain/units/secrets.py:108`). `422 secret_recipient.invalid`;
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
| `recipient_ids` | uuid[] | ≥ 2 distinct ACTIVE recipients of this workspace — the ones the client encrypted to, checked against the age header (below) |
| `station` | string ≤100 | recorded on the `secret_added` event |

The age header is plaintext once the armour is decoded, and the server
checks it against `recipient_ids` (`secrets.py::check_age_header`): it must
be an age v1 file with no passphrase (`scrypt`) stanza and at least one
non-grease stanza per claimed recipient; each claimed `age1yubikey1…` key
needs a `piv-p256` stanza carrying its tag (SHA-256 of the key's
compressed point, first 4 bytes); each claimed native `age1…` key needs an
`X25519` stanza. Other plugin recipients can only be counted. Anything
else is `422 unit_secret.invalid` (not an age file) or `422
unit_secret.recipients` (does not match the claim). The payload is never
read; the server still cannot tell whether the file decrypts.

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

- Source: `backend/app/api/routes/units_station.py`
- Service: `backend/app/domain/units/station.py`, `backend/app/domain/units/payloads.py`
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
unit.code_unknown` (`unknown`: codes this workspace never minted as blank
stickers), `422 unit.invalid` (`duplicates` in the request, or a code that
is not Crockford base32), `404 lot.not_found` / `storage.not_found`. Any of
them refuses the whole batch.

The same cap applies to `POST /api/units` with a `source_lot_id`, wherever
the unit starts: one created at a place, inside a parent or scrapped
writes its `unit_out` row, but it still takes an un-labelled piece.

- Source: `backend/app/api/routes/lot_units.py`
- Service: `backend/app/domain/units/intake.py`
