# API tokens

Audience: engineer

Personal access tokens (PATs): the non-cookie credential that lets KiCad, the
PCM repository and agent/REST callers reach the API. A token acts **as** the
user who minted it, inside exactly one workspace.

## Conventions

See [API conventions](./README.md) for envelope, errors, auth. Mounted at
`/api/tokens` **without** `_member_gate` (`backend/app/main.py`) — a viewer may
mint a token, because the token inherits the viewer role and so can do nothing
its owner couldn't. Minting is rate-limited `10/hour` per workspace; revoking
`30/minute`.

Design rationale and the CSRF argument:
[ADR-0029](../adr/0029-api-tokens-and-csrf-exemption.md).

## Using a token

Send it as an `Authorization` header on any `/api` route. Both schemes are
accepted, case-insensitively — `Token` is what KiCad's HTTP library sends,
`Bearer` is what most agent tooling defaults to:

```
Authorization: Token smk_3f1c…b9.KJ3n…Qw
Authorization: Bearer smk_3f1c…b9.KJ3n…Qw
```

Three rules follow from `backend/app/core/deps.py::get_current_user`:

1. **Any non-empty `Authorization` header commits the request to the token
   path.** There is no fallback to the session cookie — a present-but-invalid
   header is a `401`, even from a browser with a valid session. This is what
   makes the CSRF exemption safe.
2. **The workspace is pinned** to the one the token was minted in. Sending
   `X-Workspace-Id` with a different value is a `403`
   (`auth.token_workspace_mismatch`); sending the same value is fine. The
   workspace cookie is ignored. The two routes that would otherwise span
   workspaces — `GET /api/auth/me` and `GET /api/workspaces` — return only the
   pinned one, so a token can never enumerate its owner's other tenants.
3. **The membership role still applies.** A viewer's token gets `403
   resource.insufficient_role` on writes even when `read_only` is `false`.
4. **Membership is re-checked on every request.** Losing the seat is a `401
   auth.invalid_token` on every route, and removing a member also revokes
   their tokens outright.
5. **Credential and tenancy administration is refused.** See *Session-only
   routes* below.

### Plaintext format

```
smk_{token_id_hex}.{secret}
```

`smk_` is a fixed prefix so leaked tokens are greppable. The middle is the
row's primary key, which is why resolution is a PK lookup plus a constant-time
HMAC compare rather than a scan over a secret-derived column (same reasoning as
the invitation token, SEC2-013). Only `HMAC-SHA256(secret, SESSION_SECRET)` is
stored; the plaintext appears in exactly one response and is never recoverable.

### `read_only`

A read-only token refuses every method outside `GET` / `HEAD` / `OPTIONS` with
`403 auth.token_read_only`, checked in `deps.py` before any route runs. It is
the credential to hand to the KiCad HTTP library and the PCM repository, where
the plaintext ends up in a config file or a URL path.

### `scope`

`full` (the default) acts as the owner across the API and MCP. `station` is the
credential for an unattended flashing or test bench: it may only
`GET /api/units/by-code/{code}`, `POST /api/units/by-code/{code}/events` and
`POST /api/units/by-code/{code}/attachments` — see
[Units: stations](./units.md#stations). Every other route answers
`403 auth.token_scope` before any handler runs, and `/mcp` refuses it with the
usual `401`. The allow-list is `core/deps.py::station_route_allowed`, checked
in `resolve_live_token`, which every token credential passes through. A station
token cannot also be `read_only` (`422`; a CHECK constraint backs it). The
owner's role still applies: a viewer's station token can read but not post.

`secrets` is the credential for `sm-unit`'s secret commands, and the only
token scope that may move unit-secret ciphertext. It reaches
`GET /api/secret-recipients`, `GET /api/units`, `GET /api/units/by-code/{code}`,
`GET` and `POST /api/units/by-code/{code}/secrets` and
`GET /api/units/by-code/{code}/secrets/{sid}/ciphertext`, and nothing else
(`core/deps.py::scope_route_allowed`). In the other direction, the ciphertext
routes and the secret-write routes refuse a `full` token with
`403 auth.token_scope` (`core/deps.py::require_secrets_scope`): a
general-purpose token in an agent or script config cannot download or replace
device keys. A browser session is unaffected. A `secrets` token may be
`read_only` (fetch, not store). See [Units: secrets](./units.md#secrets).

### Error codes

| Status | Code | When |
|---|---|---|
| 401 | `auth.invalid_token` | Malformed, unknown id, wrong secret, revoked, expired, or the owner is no longer a member. **One code for all of them** — anything finer is an oracle. |
| 403 | `auth.token_read_only` | Non-read method with a `read_only` token. |
| 403 | `auth.token_scope` | A `station` or `secrets` token outside its allow-list, or a `full` token on a unit-secret ciphertext or write route. |
| 403 | `auth.token_workspace_mismatch` | `X-Workspace-Id` disagrees with the pinned workspace. |
| 403 | `auth.token_no_token_management` | A token-authenticated request touched a session-only route (see below). |
| 403 | `resource.insufficient_role` | The owning membership's role is too low for the route. |

## Model

`ApiTokenOut` (`backend/app/domain/tokens/schemas.py`): `id`, `label` (≤120),
`read_only`, `scope` (`full` \| `station` \| `secrets`), `created_at`, `expires_at`, `revoked_at`, `last_used_at`,
`user_email` (admin listing only). `token_hmac` has no field on any output
schema. `ApiTokenCreated` adds `token` — the one-time plaintext.

`last_used_at` / `last_used_ip` are best-effort telemetry: a failure to write
them is logged and swallowed, and the request proceeds. They are recorded
before the `read_only` check and committed independently, so a refused request
still leaves a trail; writes are throttled to one per 300s per token, so treat
the timestamp as "still in use?" rather than an access log. `last_used_ip` is
stored but deliberately not served.

## Routes

### `GET /api/tokens`

| Field | Type | Required | Notes |
|---|---|---|---|
| `all` | bool | no | Default `false`. `true` requires admin+ and returns every token in the workspace with `user_email` per row — the "revoke a departed teammate's tokens" path. `403 resource.insufficient_role` otherwise. |

Newest first. Never carries `token` or `token_hmac`.

### `POST /api/tokens`

| Field | Type | Required | Notes |
|---|---|---|---|
| `label` | string | yes | 1–120 chars. |
| `read_only` | bool | no | Default `false`. |
| `scope` | `full` \| `station` \| `secrets` | no | Default `full`. `station` with `read_only: true` is `422`. |
| `expires_in_days` | int \| null | no | 1–365, or `null` for no expiry. |

`201` with the row **plus `token`**. That response is the only place the
plaintext ever exists — there is no recovery endpoint and no admin backdoor.
Audit: `api_token.created` (comment `label=…,read_only=…,scope=…`, never the secret).

### `POST /api/tokens/{id}/revoke`

Soft revoke; idempotent (`200` on an already-revoked token, keeping the original
`revoked_at`). Own token, or any workspace token with admin+. `404` for unknown
**and** cross-workspace ids; `403 resource.insufficient_role` for a
same-workspace token belonging to someone else. Audit: `api_token.revoked`.

There is no `PATCH`, no un-revoke, and no way to read a plaintext back.

## Session-only routes

These refuse a token-authenticated request with `403
auth.token_no_token_management`, whatever the method
(`core/deps.py::forbid_api_token`):

| Route | Why |
|---|---|
| all of `/api/tokens`, `GET` included | mint a successor, enumerate or revoke siblings |
| `POST /api/workspaces` | create a tenant |
| `POST /api/workspaces/{id}/switch` | move between tenants |
| `PATCH` / `DELETE /api/workspaces/members/{id}` | change a role, remove a seat |
| `POST` / `DELETE /api/workspaces/current/catalog/tokens[/{id}]` | mint a second credential that outlives this one |
| `POST` / `DELETE /api/invitations[/{id}]`, `POST /api/invitations/accept` | invite an accomplice, join a tenant |
| `PATCH /api/workspaces/current` | rotate the workspace's provider API keys |
| `POST` / `DELETE /api/secret-recipients[/{id}]` | add its own age key, so every later unit secret is encrypted to it |

The rule behind the table: a leaked token must not be able to widen itself,
mint a second credential that outlives its own revocation, invite an
accomplice, move its owner between tenants, or erase the `last_used_at` trail
that would expose the intrusion. All of those are human-at-a-browser actions,
so they need the session cookie.

`PATCH /api/workspaces/current` is on the list because it writes the encrypted
provider credentials, even though most of its payload is ordinary settings. An
agent that needs to change a non-credential setting will need a narrower
endpoint.

Separately, the CSRF exemption for `Authorization`-bearing requests is **not**
applied under `/api/auth/`: `logout` reads the session cookie directly, so the
no-cookie-fallback rule that justifies the exemption does not cover it. No
token client calls those routes.

## Using a token with KiCad

`GET /kicad-api/v1/...` is the KiCad HTTP-library surface. It accepts any live
token — `read_only` included, since every endpoint on it is a `GET` — presented
as `Authorization: Token <plaintext>`, and answers `404` to everything else. It
is mounted outside `/api` and does **not** use the `{ data, status }` envelope:
KiCad parses fixed raw-JSON documents in which every scalar is a string.

A `read_only` token is the right credential here. Its plaintext ends up in a
`.kicad_httplib` file on a workstation, and the read-only flag bounds what a
copy of that file can do (`core/deps.py` refuses any non-`GET` before the route
sees the request).

`GET /api/eda/kicad-setup` (session-authed, normal envelope) returns everything
needed to write that file except the secret:

```json
{ "root_url": "https://…/kicad-api", "categories_ttl": 600, "parts_ttl": 60,
  "example": { "meta": { "version": 1.0 }, "name": "…",
               "source": { "type": "REST_API", "api_version": "v1",
                           "root_url": "https://…/kicad-api",
                           "token": "PASTE_YOUR_TOKEN_HERE",
                           "timeout_parts_seconds": 60,
                           "timeout_categories_seconds": 600 } } }
```

The plaintext exists exactly once, in the `POST /api/tokens` response, so the
server cannot fill in `token` — the settings UI merges the freshly minted value
in client-side and offers the finished file as a download.

`timeout_parts_seconds` / `timeout_categories_seconds` are the KiCad client's
own caches. KiCad's code defaults are 30s and 600s; we write 60s and 600s
explicitly, so the numbers a user sees in the file are the ones in effect.

Two refresh caveats worth knowing before filing a bug:

* **Category NAMES are read when the library connection is validated**, not on
  the parts cache's timer. Renaming a category in stockManager will not rename
  it in an open symbol chooser — the user has to reload the library (or restart
  KiCad) to see it.
* **A part stops being offered the moment it loses its symbol.** Archiving a
  symbol, or archiving the category whose default supplied one, drops the part
  from the listings and makes its detail a 404. That is deliberate — a chooser
  entry that can't be placed is worse than a missing one — but it means
  "my part vanished" usually means "its symbol reference no longer resolves".

Full reference for the KiCad endpoints themselves lands with the KiCad settings
page; for now the shapes are pinned by `backend/tests/test_kicad_api.py` and
described in `backend/app/domain/eda/README.md`.

## See also

- [ADR-0029](../adr/0029-api-tokens-and-csrf-exemption.md) — token design + CSRF exemption
- [ADR-0002](../adr/0002-code-enforced-workspace-isolation.md) — workspace isolation
- `backend/app/domain/tokens/README.md` — module orientation
