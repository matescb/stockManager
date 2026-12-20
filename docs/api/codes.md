# Object Codes API

Audience: engineer

Universal short codes: every part, lot, storage location, order and build in
a workspace can carry one short, human-transcribable code. Scanning or typing
the code resolves back to that exact object — the data half of an
"ID-Anything" labelling scheme. Label rendering and printing are a separate
surface; this API owns the codes and the resolver only.

## Conventions

See [API conventions](./README.md) for envelope, errors, auth. Mounted at
`/api/codes` with `dependencies=_member_gate` (`backend/app/main.py` — the
POSTs need member+, the GETs pass for viewers). Rate-limited per workspace:
`60/minute` for minting, `10/minute` for blank batches, `120/minute` for
resolving and assigning.

## Code format

Eight characters from [Crockford's base32](https://www.crockford.com/base32.html)
alphabet — `0-9` plus `A-Z` minus `I`, `L`, `O`, `U` — drawn from `secrets`
(a CSPRNG). Three properties drive that choice:

- **Transcribable.** The excluded letters are the ones people confuse with
  `1` and `0`; `U` is dropped so a random draw cannot spell an obscenity.
- **Dense in a QR.** All-uppercase-alphanumeric encodes in QR's alphanumeric
  mode rather than byte mode, so the printed symbol stays small.
- **Opaque.** The code is not derived from the row's UUID or a counter, so it
  leaks neither object counts nor ids. 32⁸ ≈ 1.1 × 10¹² per workspace.

A code is **not a secret** — it is printed on a label — but the resolver still
requires an authenticated session scoped to the owning workspace.

Lookup normalises the input before matching: upper-cases, strips grouping
hyphens/underscores/whitespace, and applies Crockford's decode aliases
(`I`/`L` → `1`, `O` → `0`). So `abcd-123o` finds `ABCD1230`.

## Model

Central polymorphic table `object_codes` (migration `0073`), not a `code`
column on five tables — see
[domain/polymorphic](../domain/polymorphic.md) for the shape and the
hard-delete contract.

`ObjectCodeOut` (`backend/app/domain/codes/schemas.py`): `code`,
`entity_type`, `entity_id`, `state` (`assigned` / `unassigned`), `batch_id`,
`label_kind`, `printed_at`, `assigned_at`. `entity_type` and `entity_id` are
both `null` while the code is a blank sticker; `batch_id` / `label_kind` are
`null` for a code minted straight onto an object.

### Blank codes (migration `0097`)

Stickers are printed **before** anything owns them: a roll of blank bag
stickers (25x25 mm) or PCB labels (10x5 mm, six across) each carry a fresh
code, and scanning one later binds it to an object. So `entity_type` /
`entity_id` are nullable, and `ck_object_codes_entity_pair` requires both
`NULL` or both set. Postgres treats `NULL`s as distinct, so any number of
blank rows coexist under `uq_object_codes_ws_entity`.

| Column | Meaning |
|---|---|
| `batch_id` | Groups the codes of one `POST /api/codes/blank` — one print run. Indexed with `workspace_id`. |
| `label_kind` | `bag` or `board` — which roll the batch is for. Open in the DB, pinned by the request schema. |
| `printed_at` | Stamped by the printing side when a row carrying the code actually printed (`print_service._stamp_printed_codes`). |
| `assigned_at` / `assigned_by` | When and by whom a blank code was bound (`users.id`, `ON DELETE SET NULL`). `NULL` for a code minted directly on an object. |

Printing reads a batch through `codes/service.py::batch_codes(db, ws=, batch_id=)`
(ordered by code, so a reprint lays out identically).

`entity_type` is a closed set, CHECK-constrained in the DB and a `Literal` in
the request schema: `build`, `lot`, `order`, `part`, `storage_location`.
`project` is deliberately absent — a code is a physical-world handle, and you
do not stick a label on a project.

Two uniqueness constraints:

| Constraint | Meaning |
|---|---|
| `uq_object_codes_ws_code` | A code is unique **per workspace**. Two workspaces may independently mint the same string; that is what lets the code stay short. |
| `uq_object_codes_ws_entity` | One code per object, forever. Also what makes get-or-create safe under concurrency — the losing INSERT re-reads the winner's code. |

## Routes

### `POST /api/codes`

| Field | Type | Required | Notes |
|---|---|---|---|
| `entity_type` | string | yes | One of the five above; anything else is `422`. |
| `entity_id` | UUID | yes | Must name a row in the caller's workspace. |

Get-or-create. Returns `200` (not `201`) with `ObjectCodeOut` — most calls
create nothing. Minting is **lazy**: nothing has a code until someone asks.

`404` when `entity_id` does not resolve in the caller's workspace. That check
runs *before* any insert: without it, a caller in workspace B could mint a
code against workspace A's part id and then resolve it, turning this endpoint
into a cross-tenant existence oracle.

`409` with `code` `code.mint_exhausted` if eight consecutive random draws all
collide — effectively unreachable, and a retry rather than a 5xx.

Audit: `object_code.minted`, written only on the call that actually mints.
`target_ids` carries `[object_code.id, entity_id]`; the comment is
`entity_type=<type>` — never the code itself.

### `POST /api/codes/blank`

| Field | Type | Required | Notes |
|---|---|---|---|
| `count` | int | yes | `1..600`. |
| `label_kind` | string | yes | `bag` or `board`. |
| `print` | bool | no | Default `false`. `true` also queues the batch on the printer — **admin+** (`403 resource.insufficient_role` for a member; minting alone stays member-level) and only for a workspace in `PRINT_WORKSPACE_IDS` (`403 printing.not_enabled`, nothing minted; see [printing](printing.md#conventions)). |
| `template_id` | uuid | no | With `print`: the template to render on. Omitted: the label kind's roll template (below). |

Mints `count` codes that name nothing, sharing one `batch_id`. Returns `200`
with `{ batch_id, label_kind, codes: [ObjectCodeOut], print }`, codes ordered
by code. A collision with an existing code costs a redraw (`INSERT … ON
CONFLICT DO NOTHING`), never a failed batch; `409 code.mint_exhausted` if
eight rounds still leave codes missing.

With `print: true` the batch is rendered in rows of the template's `columns`
and queued, one `batch_blank` print job per row, through
`label_batch.print_codes` (`backend/app/domain/printing/blank_print.py:101-138`);
`print` in the response is `{ rows, jobs: [{ id, status, media, error }] }`;
each row's job targets the codes on it (`target_type` `object_codes`,
`target_id` the codes space-separated). A row for a roll that is not loaded
stays `queued` with `error` `waiting for media <key>` — see
[printing](./printing.md). Template choice
(`blank_print.py:52-98`):

| `label_kind` | Template (by name) | Media key |
|---|---|---|
| `bag` | `Bag sticker 25x25` | `25x25x1` |
| `board` | `Board label 10x5, 6 across` | `10x5x6` |

A workspace that never seeded the built-in templates gets them seeded on the
first print (audit `label_template.defaults_seeded`). A foreign
`template_id` is `404 label_template.not_found`; a template that cannot render
the codes (a DataMatrix too small) is `400 label_template.invalid` — and the
whole request rolls back, so nothing is minted.

`printed_at` means "came out of the printer": `print-dispatch` stamps it on a
row's codes when the printer accepted that row
(`print_service._stamp_printed_codes`). A row held for another roll, or
failed because the printer was unreachable, leaves its codes' `printed_at`
as it was (`NULL` on a first print).

Audit: one `code.blank_minted` row, `target_type` `object_code_batch`,
`target_ids` `[batch_id]`, comment `count=<n>, label_kind=<kind>`; with
`print`, also `label.codes_queued` (template id + job ids).

### `GET /api/codes/blank/batches`

This workspace's blank batches, newest first (at most 200). Returns `200` with
`[{ batch_id, label_kind, total, assigned, printed, created_at,
last_printed_at }]` — `assigned` counts stickers already bound to an object,
`printed` those that ever actually printed (`blank_print.py:167-188`).

### `POST /api/codes/blank/{batch_id}/print`

Admin+, `20/minute` per workspace. Re-prints a batch: a jammed roll, a second
copy, or only the leftovers.

| Field | Type | Required | Notes |
|---|---|---|---|
| `template_id` | uuid | no | As for the mint. Omitted: the batch's label kind picks the roll template. |
| `only_unassigned` | bool | no | Default `false`. `true` prints only the stickers that name nothing yet. |
| `idempotency_key` | string | no | `1..120` chars. Omitted: a fresh key, so every click prints again. A repeated key returns the jobs it queued the first time. |

Extra fields are `422`. Returns `202` with `{ rows, jobs }`. `403
printing.not_enabled` for a workspace not in `PRINT_WORKSPACE_IDS`; `404
code.batch_not_found` for an unknown or other-workspace batch; `400
label_template.invalid` when `only_unassigned` leaves nothing to print; `409
printing.queue_full` past the per-workspace queue cap.
Audit: `label.codes_queued`.

### `GET /api/codes/blank`

Query: `batch_id?`, `state?` (`assigned` / `unassigned`), `limit` (`1..2000`,
default `600`). Codes minted blank in this workspace, newest batch first.
Returns `200` with `[ObjectCodeOut]`.

### `POST /api/codes/{code}/assign`

Body: `{ entity_type, entity_id }`, as for `POST /api/codes`. Binds a blank
code to an object of this workspace, once. Returns `200` with
`ObjectCodeOut` (`state: "assigned"`).

| Status | `code` | When |
|---|---|---|
| `404` | `code.not_found` | Unknown, malformed or other-workspace code. |
| `404` | `resource.not_found` | `entity_id` is not in this workspace. |
| `409` | `code.already_assigned` | The code already names an object — including the loser of two concurrent assigns: the `UPDATE` only matches a row whose `entity_id` is still `NULL`. |
| `409` | `code.entity_has_code` | The object already carries a code; the body has `existing_code`. One code per object, forever. |

Audit: `code.assigned`, `target_ids` `[object_code.id, entity_id]`, comment
`entity_type=<type>`.

Box intake binds a blank sticker to the new lot itself — see
[storage intake](./storage.md#post-apistoragestorage_idintake).

### `GET /api/codes/{code}`

The scan path. Returns `200` with `ObjectCodeOut`. A blank code of this
workspace answers `200` with `state: "unassigned"`, its `label_kind` and
`batch_id`, and `null` entity fields.

`404` with `code` `code.not_found` for unknown, malformed, over-long and
other-workspace codes alike — blank ones included. One response for all four:
splitting them would tell a scanner which codes exist elsewhere.

## Frontend

`/c/:code` (`web/src/routes/codes/CodeResolve.tsx`) is the scan landing page —
a printed QR encodes that path. It calls the resolver and `replace`-navigates
to the object's own detail route (`/parts/{id}/info`, `/lots/{id}/info`,
`/storage/{id}/info`, `/orders/{id}`, `/builds/{id}`), so the URL after a scan
is the object's canonical URL and Back returns to where the user was. A
blank code (`state: "unassigned"`) has nothing to open: the page renders
"Assign this sticker" (`web/src/routes/codes/AssignSticker.tsx`) instead. A
bag sticker takes the part (picked, scanned or typed MPN), the quantity and a
storage location and posts
[`POST /api/storage/{id}/intake`](./storage.md#post-apistoragestorage_idintake)
with `code`, which makes one lot bound to the sticker and then opens that
lot. A board sticker shows a neutral message until board units exist. It sits
inside the auth `Gate`, so an unauthenticated scan round-trips through
`/login` and lands back on the code.

## Don't

- **Don't derive a code from the entity UUID or a counter.** Both leak; the
  CSPRNG draw plus retry-on-collision is the whole design.
- **Don't add a FK on `entity_id`.** It is polymorphic; hard-delete cleanup
  runs through `domain/_polymorphic_cleanup.py`, which registers
  `object_codes` alongside `attachments` / `custom_fields` / `tag_links`.
- **Don't widen `entity_type` without a migration.** The CHECK constraint,
  the `Literal` in `schemas.py` and `CODE_ENTITY_TYPES` all derive from one
  definition in `backend/app/domain/codes/models.py`.
- **Don't distinguish "unknown code" from "code in another workspace"** in
  any response, log line or timing-sensitive path.
- **Don't re-assign or un-assign a code.** A printed sticker is on a
  physical bag; pointing it at another object silently breaks every scan.

## See also

- [domain/polymorphic](../domain/polymorphic.md) — the polymorphic-table contract
- [ADR-0002](../adr/0002-code-enforced-workspace-isolation.md) — workspace isolation is the caller's job
- `backend/app/domain/codes/README.md` — module orientation

## Scan lookup

### `GET /api/scan/resolve`

What a hand-scanner scan names, from any page. Read-only (no audit row), so a viewer may call it. Rate limit `240/minute` per workspace. Mounted at `/api/scan` (`backend/app/api/routes/scan.py`); the logic is `backend/app/domain/stock/scan_lookup.py::lookup_scan`.

**Query** — all optional.

| Param | Meaning |
|---|---|
| `code` | A bare object code or the label QR's `{APP_BASE_URL}/c/{code}` URL (max 512). Read with `codes/service.py::code_from_scan`: case, `-`/space and I/L/O look-alikes are normalised, and a URL on another base is not a code. |
| `bag_signature` | SHA-256 of a distributor bag label, `^[a-f0-9]{64}$`. The label itself is never sent. |
| `mpn` | An exact manufacturer part number (max 200). |

**Precedence** — object code, then a known bag, then the part number. A caller that cannot tell a bare code from an 8-character part number sends the same text as `code` and `mpn`.

**Response** — `200 OK`, one of:

```json
{ "kind": "object", "code", "entity_type", "entity_id", "name": string | null }
{ "kind": "blank_code", "code", "label_kind": "bag" | "board" | null }
{ "kind": "bag", "entity_type": "lot" | "part", "entity_id", "name",
  "part": { "id", "name", "mpn" }, "lot_id": string | null, "lot_name": string | null }
{ "kind": "part", "entity_type": "part", "entity_id", "name", "part": { "id", "name", "mpn" } }
{ "kind": "unknown" }
```

**Notes**

- `bag` points at the lot of the newest stock entry carrying the signature, or at the part when that entry has no lot. An archived part does not resolve.
- An `mpn` that starts with the ECIA label header `[)>` is never looked up as a part number.
- Something in another workspace answers `unknown`, exactly like something that does not exist.
- **Errors** — `422` for a malformed `bag_signature` or an over-long parameter; `401` without a session.
- Tests: `backend/tests/test_scan_resolve.py`.

