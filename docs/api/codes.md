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
| `printed_at` | Stamped by the printing side (`service.mark_printed`). |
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

Mints `count` codes that name nothing, sharing one `batch_id`. Returns `200`
with `{ batch_id, label_kind, codes: [ObjectCodeOut] }`, ordered by code. A
collision with an existing code costs a redraw (`INSERT … ON CONFLICT DO
NOTHING`), never a failed batch; `409 code.mint_exhausted` if eight rounds
still leave codes missing.

Audit: one `code.blank_minted` row, `target_type` `object_code_batch`,
`target_ids` `[batch_id]`, comment `count=<n>, label_kind=<kind>`.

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
blank code has no detail route yet and falls back to the not-found view. It sits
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
