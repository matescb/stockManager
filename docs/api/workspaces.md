# Workspaces API

Audience: engineer

Workspace CRUD, member management, catalog tokens, and the active-workspace cookie switch. Workspace-bound invitation creation lives here too; the public accept flow is in [invitations](./invitations.md).

## Conventions

See [API conventions](./README.md) for envelope, errors, pagination. Mounted at `/api/workspaces` (`backend/app/main.py:366`). Most routes require `CurrentWorkspace`; mutating routes are gated by `require_role(...)`.

## Workspace CRUD

### `GET /api/workspaces`

List the active memberships for the current user.

**Response** — `200 OK`

```json
{ "data": [ { "id": "…", "name": "…", "kind": "personal", "currency_default": "USD" } ], "status": { … } }
```

**Notes**

- Filters `WorkspaceMember.status == "active"` (`workspaces.py:39-43`).
- Source: `backend/app/api/routes/workspaces.py:37-49`.

### `POST /api/workspaces`

Create an additional organisation workspace owned by the current user.

**Request** — `WorkspaceCreateIn`

| Field | Type | Required | Notes |
|---|---|---|---|
| `name` | string | yes | |
| `currency_default` | string | no | ISO-4217 code; passes through to the row. |

**Response** — `201 Created`

```json
{ "data": { "id": "…", "name": "…" }, "status": { … } }
```

**Errors**

- `409 workspace.owner_cap` — the caller already owns `_OWNED_ORG_WORKSPACE_CAP = 5` organisation workspaces (`workspaces.py:34`, `workspaces.py:75-82`). Body includes `existing_count`, `cap`.

**Notes**

- Rate limit: `10/hour` per IP (`workspaces.py:53`).
- The personal workspace minted at signup is `kind="personal"` and excluded from the cap (`workspaces.py:65-74`).
- Caller becomes `WorkspaceMember(role="owner", status="active")` (`workspaces.py:86`).
- Source: `backend/app/api/routes/workspaces.py:52-87`.

### `GET /api/workspaces/current`

Return the active workspace.

**Response** — `200 OK`

```json
{ "data": {
    "id": "…", "name": "…", "kind": "organization", "currency_default": "USD",
    "lot_control_enabled": true, "serial_tracking_enabled": false,
    "catalog_enabled": true, "catalog_token_set": true,
    "parts_provider": "mouser", "has_parts_provider_api_key": true, "has_parts_provider_api_secret": true,
    "active_currencies": ["EUR", "USD"], "active_countries": ["CZ", "DE"],
    "sourcing_language_code": null,
    "active_distributors": ["DigiKey", "Mouser"],
    "scanner": "zxing", "has_scanner_license_key": false,
    "provider_credentials": [ { "provider": "mouser", "has_api_key": true, "has_api_secret": false } ]
}, "status": { … } }
```

`provider_credentials` lists the live `workspace_provider_credentials` rows — one per configured **secondary** provider, presence flags only. The primary never appears here: its key is in `has_parts_provider_api_key` / `has_parts_provider_api_secret` above. See [ADR-0031](../adr/0031-primary-and-secondary-parts-providers.md).

**Notes**

- Plaintext catalog token is never echoed; only `catalog_token_set: bool` is returned (`workspaces.py:120-122`). See [SEC2-008].
- API keys are also never echoed (`workspaces.py:124-129`).
- Active sourcing lists are echoed as JSON arrays (`workspaces.py:157-159`).
- Source: `backend/app/api/routes/workspaces.py:176-178`.

### `GET /api/workspaces/master-lists`

Return the curated source lists for workspace active currencies, countries, and distributors.

**Response** — `200 OK`

```json
{ "data": { "currencies": ["EUR", "USD"], "countries": ["CZ", "DE"], "distributors": ["DigiKey", "Mouser"] }, "status": { … } }
```

**Notes**

- The route returns backend constants so the settings UI does not hardcode the master list (`workspaces.py:181-189`).
- Source: `backend/app/domain/workspaces/master_lists.py`.
- Source: `backend/app/api/routes/workspaces.py:181-189`.

### `GET /api/workspaces/current/scanner-license-key`

Decrypt and return the Scandit license key for the scanner mount.

**Response** — `200 OK`

```json
{ "data": { "license_key": "…" }, "status": { … } }
```

**Notes**

- Gated `require_role("member")` because the SDK key is a paid third-party credential (`workspaces.py:142-145`).
- Decrypts at the boundary — column stores Fernet ciphertext post-migration `0016` (`workspaces.py:155-157`).
- Source: `backend/app/api/routes/workspaces.py:142-157`.

### `PATCH /api/workspaces/current`

Update workspace settings, rotate provider/scanner credentials, and (re)mint the default catalog token.

**Request** — `WorkspacePatch` (partial). Notable fields:

| Field | Type | Notes |
|---|---|---|
| `name`, `currency_default`, `lot_control_enabled`, `serial_tracking_enabled` | scalar | Direct attribute assignment (`workspaces.py:188-189`). |
| `catalog_enabled` | bool | Enabling for the first time mints a token (`workspaces.py:197-205`). |
| `regenerate_catalog_token` | bool | Pop-only flag; forces a new default token even if one exists (`workspaces.py:163`). |
| `parts_provider` | string | `"mouser"` / `"digikey"` / `"none"`. |
| `parts_provider_api_key` | string | Encrypted via `app.core.secrets.encrypt`; empty string clears (`workspaces.py:175-178`). |
| `parts_provider_api_secret` | string | Same encrypt-or-clear (`workspaces.py:179-182`). |
| `scanner` | string | `"zxing"` / `"scandit"`. |
| `scanner_license_key` | string | Encrypt-or-clear (`workspaces.py:183-186`). |
| `sourcing_country_code` | string \| null | Optional TrustedParts country default. Non-null values are uppercased and must be present in `active_countries`; otherwise the route returns `422` with `code: "invalid_country_code"` (`workspaces.py:52-111`, `workspaces.py:284`). |
| `sourcing_currency_code` | string \| null | Optional TrustedParts currency default. Non-null values are uppercased and must be present in `active_currencies`; otherwise the route returns `422` with `code: "invalid_currency_code"` (`workspaces.py:52-111`, `workspaces.py:284`). |
| `sourcing_language_code` | string \| null | Optional TrustedParts spec translation language. Allowed values: `de`, `en`, `es`, `fr`, `it`, `pt`, `ja`, `zh-hans`, `zh-hant`; `null` omits `LanguageCode` so TP uses its default (`schemas.py:31-41`, `client.py:171-173`). |
| `active_currencies` | string[] | Non-empty ISO-4217 uppercase codes; each matches `^[A-Z]{3}$` (`schemas.py:26`, `schemas.py:68`). |
| `active_countries` | string[] | Non-empty ISO-3166 alpha-2 uppercase codes; each matches `^[A-Z]{2}$` (`schemas.py:27`, `schemas.py:69`). |
| `active_distributors` | string[] | Non-empty distributor names; each is trimmed and limited to 120 chars (`schemas.py:28-30`, `schemas.py:70`). |

**Response** — `200 OK` — same shape as `GET /current`. When a token was minted in the same call, includes `catalog_token_plaintext` exactly once (`workspaces.py:131-133`).

**Notes**

- Gated `require_role("admin")` (`workspaces.py:160`).
- A new token revokes all prior `label IN ('default', 'default (legacy)')` rows in `workspace_catalog_tokens` and inserts a fresh `label="default"` row (`workspaces.py:213-232`). User-labelled tokens are untouched.
- Credential rotation emits an audit row `workspace.credentials_rotated` listing only field names (`workspaces.py:234-244`).
- Active-list updates emit `workspace.active_lists_updated` with changed field names and values (`workspaces.py:308-323`).
- Source: `backend/app/api/routes/workspaces.py:160-246`.

### `PUT /api/workspaces/current/provider-credentials`

Set or clear one provider's credentials in `workspace_provider_credentials` — how a **secondary** parts provider is configured. The primary's own key still rides on `PATCH /current`.

**Body**

```json
{ "provider": "mouser", "api_key": "…", "api_secret": "…" }
```

- `provider` — `mouser`, `digikey` or `jlcpcb`. Anything else is `422` (pydantic `Literal`). Naming the workspace's own `parts_provider` is `400` `workspace.provider_is_primary`: this table holds secondaries only, and two credential stores for one provider means clearing either reports success while the other keeps authenticating.
- `api_key` / `api_secret` / `api_extra` — omitted leaves the stored value alone, `""` clears it. At least one must be present, else `422`. Clearing every field retires the row.
- `api_extra` is JLCPCB's third value and is `422` for any other provider. JLCPCB takes App ID as `api_key`, access key as `api_secret`, secret key as `api_extra` (migration 0099). If JLC's IP whitelist is on, the production server's address must be on it. JLCPCB can never be the primary (`PATCH /current` does not list it).

**Response** — `200 OK` with `{ provider, has_api_key, has_api_secret, has_api_extra, provider_credentials }`. No credential is ever echoed.

**Notes**

- `require_role("admin")` + `Depends(forbid_api_token)` — session-cookie only, same reasoning as `PATCH /current` (ADR-0029): a leaked admin token must not be able to swap the workspace's provider key for one it controls.
- Rate limit: `30/minute` per workspace.
- Values are encrypted at rest with `core/secrets.py` (same keyring as the legacy columns).
- Audit: `workspace.credentials_rotated`, comment `provider=<name>,fields=<names>` — field NAMES only, never values.
- Source: `backend/app/api/routes/workspaces.py`.

## Catalog tokens

These manage the `workspace_catalog_tokens` rows that gate `/catalog/*` access. See [catalog](./catalog.md) for the public side.

### `GET /api/workspaces/current/catalog/tokens`

List all (active and revoked) tokens.

**Response** — `200 OK`

```json
{ "data": [ { "id": "…", "label": "default", "created_at": "…", "last_used_at": "…", "revoked_at": null } ], "status": { … } }
```

**Notes**

- Gated `require_role("admin")` (`workspaces.py:272-275`).
- `token_hmac` is never serialised (`workspaces.py:254-269`).
- Source: `backend/app/api/routes/workspaces.py:272-288`.

### `POST /api/workspaces/current/catalog/tokens`

Mint a new token.

**Request** — `CatalogTokenIn`

| Field | Type | Required | Notes |
|---|---|---|---|
| `label` | string | yes | |

**Response** — `201 Created`. The plaintext is included as `token` exactly once.

```json
{ "data": { "id": "…", "label": "ci", "created_at": "…", "last_used_at": null, "revoked_at": null, "token": "<plaintext>" }, "status": { … } }
```

**Notes**

- Gated `require_role("admin")` (`workspaces.py:294`).
- Plaintext is `secrets.token_urlsafe(32)`; only `_hmac_token(plaintext)` is persisted (`workspaces.py:307-316`).
- Source: `backend/app/api/routes/workspaces.py:291-317`.

### `DELETE /api/workspaces/current/catalog/tokens/{token_id}`

Revoke a token (sets `revoked_at`).

**Errors**

- `404 resource.not_found` — token absent, cross-workspace (404, never 403), or already revoked (`workspaces.py:329-341`).

**Notes**

- Gated `require_role("admin")` (`workspaces.py:322`).
- Source: `backend/app/api/routes/workspaces.py:320-343`.

## Members

### `GET /api/workspaces/members`

List members of the current workspace, joined with their `users` row.

**Response** — `200 OK`

```json
{ "data": [ { "id": "…", "user_id": "…", "email": "…", "name": "…", "role": "owner", "status": "active" } ], "status": { … } }
```

**Notes**

- Source: `backend/app/api/routes/workspaces.py:346-368`.

### `PATCH /api/workspaces/members/{member_id}`

Change a member's `role` or `status`.

**Request** — `MemberPatch` (partial; `role`, `status`).

**Errors**

- `404 workspace.member_not_found` — wrong workspace or unknown id (`workspaces.py:386-391`).
- `403 workspace.owner_only` — non-owner tried to grant or revoke `owner` (`workspaces.py:400-405`).
- `400 workspace.last_owner` — would leave zero active owners (`workspaces.py:406-412`).

**Notes**

- Gated `require_role("admin")`; owner-related transitions additionally require the caller to be an owner (`workspaces.py:383`, `workspaces.py:392-405`).
- Source: `backend/app/api/routes/workspaces.py:383-415`.

### `DELETE /api/workspaces/members/{member_id}`

Hard-delete a member row.

**Errors**

- `404 workspace.member_not_found` (`workspaces.py:421-426`).
- `400 workspace.self_remove` — caller tried to remove themselves (`workspaces.py:427-432`).
- `400 workspace.last_owner` — would leave zero active owners (`workspaces.py:433-438`).

**Notes**

- Gated `require_role("admin")` (`workspaces.py:418`).
- Source: `backend/app/api/routes/workspaces.py:418-440`.

## Active-workspace cookie

### `POST /api/workspaces/{workspace_id}/switch`

Set the `stockmgr_workspace` cookie to a workspace the caller is an active member of.

**Response** — `200 OK`, body `{ "workspace_id": "…" }`. Cookie attributes: `httponly=True`, `secure` only in `prod`, `samesite=strict`, `max_age = 365 days`, `path=/` (`workspaces.py:490-498`).

**Errors**

- `404 workspace.not_found` — no active membership for the user in the target workspace (`workspaces.py:461-475`).

**Notes**

- Pre-fix this route accepted any string and was unauthenticated; see the in-source comment for the SEC2-004 history (`workspaces.py:450-460`).
- Source: `backend/app/api/routes/workspaces.py:443-499`.

## Invitations (workspace-scoped)

The create / list / revoke endpoints live on `/api/invitations` (the router is mounted there; see `backend/app/main.py:378`). They require workspace context; documented in [invitations](./invitations.md) alongside the public accept route.
