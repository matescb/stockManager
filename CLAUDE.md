# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Orientation

`docs/README.md` is the audience map — it routes engineers, on-call, and end
users to the right shelf. The tree below lists the canonical references in
the order a new engineer should read them.

**Cold-start (read in order):**

- `docs/ARCHITECTURE.md` — stack, repo layout, the ledger model, workspace
  isolation, API envelope, domain decomposition, migrations, frontend
  conventions. The single most load-bearing file in this repo. Don't
  restate things from there in code or new docs — link to it.
- `docs/development.md` — local dev + how to run tests outside Docker.
- `docs/deployment.md` — prod architecture, CI/CD, ops, backups.

**Reference shelves (engineer):**

- `docs/api/` — per-router REST reference (22 areas + envelope/error/auth
  conventions).
- `docs/domain/` — entity & data-model reference; `data-model.md` has the
  full ER diagram.
- `docs/frontend/` — frontend developer guide (routing, lib/api, TanStack
  patterns, components, scanner, testing).
- `docs/adr/` — architecture decision records. ADRs 0001–0017 are
  retro-documented and codify every "Hard invariant" and "Things that
  have bitten us" rule below; 0018 (prod SMTP fail-closed) is the
  first non-retro entry. When you find yourself about to undo one of
  those rules, read the ADR.
- `docs/phases/NN-*.md` — per-feature rationale (Phases 1–13). 1–3 are
  retro-documented from migrations; 11–13 cover post-Phase-10 work.
- `CHANGELOG.md` — release notes; phase docs 11–13 expand the buckets.
- In-tree module READMEs at `backend/app/domain/*/README.md`,
  `backend/app/{api/routes,core}/README.md`,
  `web/src/{lib,components,routes}/README.md` — short orientation,
  link out to `docs/`.

**Ops shelf (on-call):**

- `docs/runbooks/` — ops playbooks: secret-rotation, backup-restore,
  prod-rollback, migration-recovery, sentry-triage, on-call-quickstart,
  incident-response, smtp-outage, provider-outage, workspace-recovery,
  spec-normalize, and more. `docs/runbooks/README.md` is the index and
  has the severity matrix.

**End-user shelf:**

- `docs/user/` — end-user help pages (audience: operator/warehouse staff).
  Engineer-only links should never point here, and vice versa.

**Doc-author guide:**

- `docs/STYLE.md` — every page in `docs/` conforms to it. Read before
  contributing.

## Commands

### Dev loop (Docker)

```bash
cp .env.example .env   # first time only — set SESSION_SECRET
make dev-up            # http://localhost:5173, API at :8000/api
```

Backend container runs `alembic upgrade head` before uvicorn — no manual
migrate step in dev. Web container runs `vite --reload`.

The dev compose file is `docker-compose.dev.yml`; the prod compose file is
`docker-compose.prod.yml`. The `Makefile` wraps both so neither is the
implicit default (avoids running the dev stack on prod by muscle memory).

### Tests

```bash
docker compose -f docker-compose.dev.yml exec backend pytest               # all backend tests
docker compose -f docker-compose.dev.yml exec backend pytest -k <name>     # single test by name
cd web && npm test                                                           # vitest (currently sparse)
```

Outside Docker, the backend test suite needs a real Postgres (no SQLite
fallback — schema uses `UUID`, `ARRAY`, `Numeric`). `tests/conftest.py`
defaults `DATABASE_URL` to
`postgresql+psycopg://stockmgr:stockmgr@127.0.0.1:5432/stockmgr_test`, so
with a local Postgres listening on `127.0.0.1:5432` and the `stockmgr` user
(password `stockmgr`, `CREATEDB` privilege) you can simply run:

```bash
cd backend && python -m pytest -q
```

The test DB (`stockmgr_test`) is auto-created by conftest if it doesn't
exist. For a non-default host/port/credentials, set `TEST_DATABASE_URL`:

```bash
TEST_DATABASE_URL=postgresql+psycopg://stockmgr:stockmgr@127.0.0.1:5432/stockmgr_test \
  python -m pytest -q
```

Note: the dev compose file does not publish Postgres to the host, so host
pytest needs a separately installed local Postgres (not the Docker one).
`tests/conftest.py` drops + recreates the public schema between tests.

### Build / lint

CI runs both `ruff` (Python) and `eslint` (JS/TS) as **baseline-blocking**
gates — they fail only on violations that are NEW relative to the
checked-in baselines (`.ruff-baseline.txt` and `.eslint-baseline.txt`).
`tsc -b` (via `npm run build`) and `pytest` are the other static checks.
To update the baselines after intentional cleanup, see
`docs/development.md` — "Updating lint baselines".

### Migrations

```bash
DATABASE_URL=… alembic revision --autogenerate -m "what changed"
```

Then rename the generated file to `NNNN_short_name.py`, where `NNNN` is the
next two-digit (zero-padded) integer continuing the existing chain in
`backend/alembic/versions/`. The revision ID inside the file is the same
`NNNN` string. Review the autogen output — known gaps are listed in
`docs/development.md`.

**Don't edit a migration file once it's been merged to `main`** — it's
already been applied in prod by the auto-deploy. Add a new migration
instead.

## Hard invariants

These are easy to violate by accident; if your change would break one of
them, that's the bug.

- **No `inventory.qty` column.** Stock is an append-only ledger
  (`stock_entries`). All quantity reads go through
  `domain/stock/service.py::current_quantity` or roll-ups built on it.
  Never compute "current stock" by joining or aggregating outside that
  service.
- **Workspace isolation is enforced in code, not the DB** — except
  `parts.default_storage_location_id`, which is additionally enforced by a
  Postgres BEFORE trigger (`parts_default_storage_workspace_check`, migration
  0036). Every query in every service filters by `ws.id`, and every
  cross-table FK lookup is followed by a `workspace_id` equality check. There
  is no row-level security. New endpoints must replicate this; pin it with a
  test in `tests/test_workspace_isolation.py` style.
- **API envelope.** Every response is `{ data, status }` — never a bare
  payload. Server-side use `responses.ok()` / `responses.err()`.
  Client-side `lib/api.ts` unwraps `data` and throws `ApiError(status,
  body, msg)` on non-2xx; that body is the dict from `HTTPException(detail=…)`,
  which `core/responses.py::http_exception_handler` spreads onto the
  response (e.g. 409 returns `{ existing_id, existing_name, … }`).
- **MPN uniqueness per workspace.** Partial unique index
  `uq_parts_ws_mpn` (`WHERE mpn IS NOT NULL AND archived_at IS NULL`).
  Create-part returns 409 with `existing_id` + `existing_name` on
  collision.
- **Content-addressed assets.** Provider images and datasheets are
  downloaded once, stored at `{UPLOAD_DIR}/parts/{ws_id}/{sha}.{ext}`,
  served via `GET /api/parts/assets/{ws_id}/{filename}` (optional `?name=`
  for the Save-As dialog). Don't change the URL structure — `PartInfo`
  builds it directly with `withDownloadName()`. Because the path is a
  content hash, two parts with the same file share it: the attachment
  delete route only unlinks when no other attachment in the workspace
  references the same `storage_key`.
- **The datasheet / document backfill fetches without a host allow-list;
  the resolved IP is pinned instead.** `domain/parts/services/assets.py` drops
  `_ALLOWED_HOSTS` only when BOTH `kind` is in `_UNRESTRICTED_KINDS`
  (`"datasheet"`, `"document"`) AND the caller passes `allow_any_host=True`.
  The only callers that opt in are the two halves of the `datasheet-backfill`
  cron job (`services/datasheets.py`, `services/documents.py` — ADR-0036:
  app notes, PCNs, manuals, agent-queued PDFs, under one lock and one 500s
  run budget). Queuing a document (`queue_media_links` on create / refresh,
  the `request_part_document` MCP tool) is a DB write and never fetches;
  request-path
  callers (`fetch_provider_asset`, used by provider import/refresh) keep
  the allow-list, so no HTTP request can reach an arbitrary host or block
  the single worker on a vendor timeout. Why at all: 249 of 257 prod
  datasheets live on 40+ manufacturer domains, so the list localised
  nothing. What carries the weight: `_resolve_pinned_ip` resolves ONCE,
  refuses the host if *any* returned address fails `is_global`, and the
  request goes to that **IP literal** with `Host:` and the `sni_hostname`
  extension preserving the real name — so httpx never re-resolves and
  check/connect cannot disagree. Plus HTTPS-only, `follow_redirects=False`,
  no `user:pass@` URLs, the 10 MB streaming cap, a 45s wall-clock budget
  enforced at the socket by `assets._Watchdog` (httpx's timeout is
  per-operation, so a slow-dribble host — body, headers or TLS handshake —
  never trips it; don't go back to a between-chunks clock check), the
  attempt committed BEFORE each fetch so a killed run cannot leave a hanging
  URL first in line,
  magic-byte validation and PDF-only. The per-host throttle is gated on the
  same opt-in and must stay that way: it is a blocking sleep, and
  bulk-import-from-scan fetches up to 50 images from one CDN host inside a
  single 60s request. Don't add a kind to `_UNRESTRICTED_KINDS`, don't pass
  `allow_any_host` from a route or an MCP tool, don't fetch when queuing a
  document, don't throttle the request path, don't connect by hostname,
  don't follow redirects. ADR-0033 + ADR-0036;
  `tests/test_datasheet_fetch_policy.py` pins all of it (including a source
  scan for who opts in).
- **Outbound asset fetches must send a User-Agent.** httpx's default
  (`python-httpx/…`) is 403'd by Akamai-fronted vendor origins — that, not
  the pinned IP-literal request shape, is why the first production backfill
  stored nothing. Measured across 8 hosts: the pinned shape and a plain
  hostname request get identical results everywhere, so the pinning is not
  the problem and must not be "fixed". `ASSET_FETCH_USER_AGENT` defaults to
  `Mozilla/5.0 (compatible; stockmanager-datasheet-fetcher/1.0; +<APP_BASE_URL>)`.
  Don't default it to a fake browser string — that impersonates Chrome, and
  it was measured to buy nothing the compatible form doesn't. ADR-0033
  postscript.
- **`bag_signature`** on `stock_entries` is the SHA-256 of the normalised
  raw bag code. Re-scanning a bag matches the same signature, which is
  how the inline "Found bag" UI works. If you touch
  `web/src/lib/bagCode.ts`, keep the normalisation order the same — the
  signature is the only stable correlation key.
- **Provider catalog vs spec keys.** `web/src/lib/providerCatalog.ts`
  defines which custom-field keys are catalog metadata (price, stock,
  manufacturer URL, …) vs user-curated specs. The PartSpecs and
  PartSourcing tabs split on this boundary; server-side, the catalog
  field shapes live in `backend/app/domain/parts/providers/base.py`
  and the reserved custom-field keys live in
  `PROVIDER_RESERVED_CUSTOM_FIELD_KEYS` in
  `backend/app/domain/parts/provider_fields.py`. Adding a new catalog
  field needs the FE list AND the relevant server-side touchpoint.
- **One primary parts provider, many secondaries, disjoint field
  namespaces — except canonical specs.** `workspaces.parts_provider` is
  the primary: it owns the part columns, `parts.linked_*`, and the
  un-namespaced `source='provider'` CATALOG fields. A secondary
  (credentials in `workspace_provider_credentials`) writes
  `"{provider}:"`-prefixed catalog fields, and the only part column it
  may touch is a NULL `category_id` (filling one is not a claim on the
  part's identity; overruling one is, and never happens). **Both tiers
  write un-namespaced CANONICAL spec keys** (`resistance`, not
  `mouser:Resistance`) — that is the point of having a second provider,
  since parametric data under a prefix nothing reads is not "loading the
  specs from both". Ownership for the refresh's trailing "delete rows
  absent from my payload" pass is therefore per ROW, through
  `provider_fields.py::provider_wrote_custom_field_row` — the ONE
  ownership predicate, asked by both things that remove data (the delete
  pass and unlink). A canonical key is the stamped writer's and nobody
  else's; every other key goes by namespace and tier. Both halves are
  load-bearing: provenance on a non-canonical key would let unlinking a
  demoted primary take the part's `image_url` and `datasheet_url`, and a
  claim on an UNSTAMPED canonical row would let a secondary delete the
  rows the A5 backfill has not stamped yet. WRITING is the looser rule
  and lives in `spec_schema.provider_outranks`, which treats a NULL
  `provider` as claimable and sends a contested key to the higher
  `PROVIDER_PRECEDENCE` (DigiKey > Mouser) rather than to whoever
  refreshed last. `services/spec_reconcile.py` is the ONLY writer, for
  the create path and the refresh path alike. The primary's credentials
  live in the legacy `workspaces.parts_provider_api_*` columns, NOT in
  `workspace_provider_credentials` — that table holds secondaries only,
  migration 0070 backfills nothing into it, and the PUT route refuses the
  primary, so no provider ever has two credential stores. ADR-0031 +
  ADR-0034; `tests/test_secondary_provider.py` pins both directions.
- **Polymorphic cleanup on hard delete.** `attachments`, `custom_fields`,
  and `tag_links` have no FK on `object_id`. Hard-deleting a registered
  parent (`part`, `order`, `project`, `build`, `lot`, `storage_location`)
  relies on `domain/_polymorphic_cleanup.py` `before_delete` listeners,
  registered by `domain/all_models.py` and the API helper import path; do
  not bypass them with bulk ORM deletes.
- **No `verify=False` on httpx clients.** CI greps for `verify=False`,
  `trust_env=False`, `ssl=False` under `backend/app/`. Annotate with
  `# noqa: tls-verify` if intentional (e.g. internal test doubles).
- **Universal `audit_log` for workspace mutations.** Every successful
  workspace-scoped API mutation writes one row through
  `domain/audit/service.py::log` in the same transaction as the business
  change. `audit_log.workspace_id` is nullable only for auth/system events
  that have no workspace context; workspace-scoped consumers must filter by
  workspace_id and decide explicitly whether to include workspace-less rows.
  Include stable target IDs when available and keep comments to
  low-sensitivity summaries such as changed field names. Never put plaintext
  credentials, provider API keys, verification tokens, raw bag codes, or
  other secrets in `audit_log.comment`.
- **Units: the event log is the truth (ADR-0038).** `unit_events` is
  append-only (trigger). `units.state`, `fw_*`, `storage_location_id`,
  `place_id` and `parent_unit_id` are a cache written ONLY by
  `domain/units/service.py::record_event`, in the event's transaction;
  `tests/test_units.py` replays the log against the cache and statically
  refuses any other writer. A lot-sourced unit touches the ledger only when
  it leaves or re-enters the owner's stock, through
  `stock/service.py::unit_leaves_stock` / `unit_returns_to_stock` — never a
  direct `StockEntry(` in units code. A unit's code is an ASSIGNED blank
  sticker (`assign_code_to_unit`) or a minted one.
- **Unit secrets are ciphertext only.** The server stores age ciphertext
  encrypted to two or more registered recipients and has no key and no
  decrypt path. `UnitSecret.ciphertext` is deferred; only
  `domain/units/secrets.py` reads it, and only `GET …/secrets/{id}/ciphertext`
  (owner/admin, audited) returns it. No MCP tool touches a secret table.
  Ciphertext moves in or out only over a browser session or a
  `scope: secrets` token (`core/deps.py::require_secrets_scope`); a `full`
  token is refused, and changing the recipient list is session-only.
- **Station tokens are an allow-list.** A `scope: station` token may only
  read a unit by code and post bench events / a report on it
  (`core/deps.py::station_route_allowed`, checked in `resolve_live_token`);
  MCP refuses it. Don't widen the list; `tests/test_units_station.py` pins it.

## Things that have bitten us — don't undo

- **`docker-compose.prod.yml` `command:` is a single-line JSON-array
  exec form.** YAML folded scalar (`>`) preserved newlines on indented
  continuation lines, so `--proxy-headers --forwarded-allow-ips=*`
  ran as a separate (failing) shell command. Result: slowapi bucketed
  every client by the docker bridge IP. If you reformat the compose
  file, keep the array form.
- **`backend-init` one-shot service handles `chown /data` before `backend`
  starts.** The backend Dockerfile sets `USER appuser` (UID 1000); the
  runtime container has no root privileges. Ownership of the `uploads`
  named volume is fixed by `backend-init` (`restart: no`,
  `command: ["sh","-c","chown -R 1000:1000 /data"]`) which runs as root
  and exits cleanly. `backend` declares
  `depends_on: backend-init: condition: service_completed_successfully`
  so it waits for a clean exit. Don't reintroduce gosu or a root-prefixed
  `command:` in the backend service — that was the pattern this replaced.
- **Session cookie `secure` is gated on `APP_ENV == "prod"`** in
  `backend/app/api/routes/auth.py::_set_session_cookie`. Don't make it
  unconditional — local dev runs over HTTP and the cookie wouldn't
  round-trip.
- **uvicorn runs `--workers 1`** in prod. slowapi's bucket store is
  per-process; bumping workers multiplies the effective rate limit.
  If traffic ever justifies more, switch slowapi to a Redis backend
  first.
- **`web/vite.config.js`** is auto-emitted by the composite TypeScript
  project — gitignored. Don't commit it.
- **`--timeout-graceful-shutdown` must be less than `stop_grace_period`.**
  The backend uvicorn command uses `--timeout-graceful-shutdown 25` and the
  service has `stop_grace_period: 30s`. Keep the uvicorn value at least 5s
  below the compose value so Compose's SIGKILL never fires during a clean
  drain (INFRA2-014).
- The repo has had transient `review-*` directories and stray venvs
  appear at the root in past sessions. They're gitignored; don't
  unignore them.
- **Sourcing `est_purchase_cost` still prices the requested build when
  after-purchase capacity floors to zero.** Do not let integer capacity
  floors suppress a priced offer at low build quantities.
- **TrustedParts v2 has no structured lead time.** The pinned schema exposes
  unstructured `Stock.Availability` only; `lead_time_days=None` from the TP
  adapter is intentional. Do not re-file this as a bug or add availability-text
  regex heuristics without a new product decision.
- **Sentry auth token must not enter the Docker build context.** Source-map
  upload is handled by the CI `web-build` job (`npx @sentry/cli sourcemaps
  upload`) after `npm run build`, gated on push to `main`. `SENTRY_AUTH_TOKEN`
  / `SENTRY_ORG` / `SENTRY_PROJECT` are GitHub Actions secrets — do **not**
  add them back to `web/Dockerfile.prod` ARG/ENV or `docker-compose.prod.yml`
  build args (INFRA2-010).
- **Base images are digest-pinned (INFRA2-015).** `backend/Dockerfile` and
  `web/Dockerfile.prod` use `FROM image@sha256:<digest>` — do **not** loosen
  to a bare tag. Digests are rotated by Dependabot weekly (`.github/dependabot.yml`).
  To bump manually: `curl -s https://registry.hub.docker.com/v2/repositories/library/<image>/tags/<tag>
  | python3 -c "import sys,json; print(json.load(sys.stdin)['digest'])"`,
  then update the `@sha256:` line and the `# Digest pinned on` comment.
- **Sourcemaps are only emitted in CI.** `web/vite.config.ts` gates
  `build.sourcemap` on `SENTRY_AUTH_TOKEN` presence (INFRA2-015). VPS builds
  without the token produce no `.map` files, so the Docker build cache is
  clean. The `find -name '*.map' -delete` in `web/Dockerfile.prod` remains
  as belt-and-braces for edge-case local builds.
- **"Step 1 of N" PRs must not close the parent issue.** Using `Closes #N`
  on a partial PR auto-closes the issue the moment the PR merges, leaving the
  remaining steps with no tracking. Use `Refs #N` instead, or file a follow-up
  issue and link it. Full rule in `CONTRIBUTING.md` (multi-step issues rule).
- **Periodic jobs run through one scheduler path.** ADR-0021 chooses a
  `backend-cron` sidecar + CLI entry point; don't add parallel APScheduler,
  FastAPI lifespan, host cron, or systemd-timer jobs for app maintenance.
- **Active-list migrations must preserve saved workspace defaults.** When a
  new active list is introduced, backfill it from any existing per-workspace
  value; FB-003a missed this for sourcing distributors and FB-007 fixed it.
- **Five backend-cron sidecars run separate cadences.** `backend-cron`
  handles the hourly TrustedParts cache sweep (`sourcing-cache-sweep`),
  `backend-cron-alerts` handles the 15-minute alert evaluator
  (`sourcing-alerts-evaluate`), `backend-cron-sessions` handles
  auth-retention purges (`session-purge` and `password-reset-purge`) in
  parallel subshell loops, `backend-cron-printing` handles label
  printing (`print-dispatch` every 60s, `print-job-reconcile` every 300s),
  also in parallel subshell loops, and `backend-cron-datasheets` handles
  the local datasheet backfill (`datasheet-backfill`, hourly by default;
  the same run then downloads queued part documents — ADR-0036).
  They share the same `run_job` registry per ADR-0021; adding another
  cadence means another sidecar, not a parallel scheduler.
- **Operator-run jobs never get a sidecar.** `spec-normalize`,
  `category-seed`, `cad-wire`, `category-refine`, `symbol-collapse`,
  `footprint-collapse`, `footprint-dedupe`, `model-placement-fit`,
  `part-rename` and `provider-refresh` are registered with
  `takes_options=True` (the parametric-CAD ones in
  `cli/run_job_operator.py::PARAMETRIC_CAD_JOBS`): they are
  `--dry-run` by default, `--apply` is explicit, a dry run ends in
  ROLLBACK inside `run_job`, they write no heartbeat, and the ones that
  rewrite values in place (`requires_report=True`) refuse `--apply`
  without `--report`. Passing `--apply` to a scheduled job exits 2. A
  human runs them from `docs/deployment.md` → "Operator-run jobs" (dry
  run → read the CSV → `pg_dump` → `--apply`); don't add them to a
  compose loop or a cron sidecar, and don't make a scheduled job take
  options. The parametric-CAD jobs run in a fixed order — category-seed →
  cad-wire → category-refine → spec-normalize → symbol-collapse →
  footprint-collapse → footprint-dedupe → part-rename --strip-role —
  per `docs/runbooks/parametric-cad-rollout.md`.
- **`provider-refresh` spends a metered external allowance, and stops
  when it runs out.** DigiKey and Mouser free tiers are ~1,000 calls a
  day. The job sleeps between calls, commits per batch of 25 parts so a
  run cut short keeps what it finished, and exits **3** — not 0, not 2 —
  when a provider reports quota, having written the CSV first.
  Detection matches the MESSAGE as well as the status code because
  DigiKey reports a 429 as a clean `{"found": false, "message":
  "DigiKey rate limit reached"}`; reading that as a miss would record
  "the provider has never heard of this part" for the whole rest of the
  catalogue. The sweep requires an EXACT MPN match on EVERY pair, linked
  or not — DigiKey falls back to a fuzzy keyword search and Mouser
  matches partially, so a near miss would write another product's specs
  onto the part and re-file it under that product's taxonomy. A
  reformatted MPN reading as `miss` in the CSV is the intended cost.
  `--link-missing-providers` adds SECONDARIES only: adding the primary
  would run the primary path on parts it has never owned, rewriting six
  columns from a provider nobody chose for them, and the unlink route
  refuses a primary so the runbook's rollback would not work. A dry run
  downloads NO assets — a file in `UPLOAD_DIR` is the one side effect a
  rolled-back savepoint cannot take back. Don't relax any of these.
- **One refresh implementation, two callers.**
  `domain/parts/services/provider_refresh.py::refresh_part` is used by
  `POST /api/parts/{id}/refresh-from-provider` and by the
  `provider-refresh` job. A second copy would be a second set of answers
  to the questions ADR-0031 (who owns which column, whose namespace a
  key sits in) and ADR-0034 (the spec schema) settled once. The sweep
  builds one provider client per WORKSPACE and passes it in, because
  `DigiKeyProvider` caches its OAuth token on the instance and a client
  per part would spend one token request per part out of the same daily
  allowance.
- **`backend-cron-datasheets` is the only cron sidecar that mounts the
  `uploads` volume.** It writes fetched PDFs into
  `{UPLOAD_DIR}/parts/{ws_id}/`. Don't drop the volume from that service,
  and don't add it to the others — they have no business writing files.
- **`PRINT_HOST` empty means printing is disabled, and that is the shipped
  prod default.** The printer is only reachable through a reverse-SSH
  tunnel + socat bridge + ufw rule that a human sets up on the VPS by hand
  (`docs/deployment.md` — "Label printer connectivity"). Nothing in the
  deploy automates it, so `print-dispatch` short-circuits to a no-op rather
  than failing every queued job against a sink that was never meant to
  exist yet. Don't "fix" that by letting the dispatcher run unconditionally.
- **TrustedParts generated models are schema-pinned.** Refresh
  `docs/schemas/trustedparts-v2.json` with `make refresh-tp-spec`, regenerate
  `backend/app/domain/sourcing/_generated/` with `make regen-tp-models`, and
  keep the AUTO-GENERATED header intact. ADR-0022 owns the pinning and CI drift
  gate; client integration belongs to the follow-up PR, not the foundation PR.
- **Maintenance mode is toggled by the deploy script via
  `a2enconf parts-maintenance`.** Do not bypass the deploy path without
  also disabling it with `a2disconf parts-maintenance`.
- **Hard deletes preserve independent stock history.** Parts use
  `ON DELETE SET NULL` for both `stock_entries.part_id` and `lots.part_id`;
  workspace FK triggers validate all parent refs on INSERT but only changed
  refs on UPDATE. Full policy: `docs/adr/0028-hard-delete-policy-and-workspace-trigger-contract.md`.

## Frontend conventions worth preserving

- All HTTP goes through `web/src/lib/api.ts` (`get` / `post` / `patch` /
  `delete` / `upload`) so the session cookie rides along
  (`credentials: "include"`) and `ApiError` is uniform.
- Server state lives in TanStack Query; query keys are
  `[<resource>, <id?>, <sub?>]`. Mutations invalidate by key prefix.
- `components/DataTable` does search, sort, hidden columns, CSV export,
  and now multi-select. Use it before rolling your own table.
- The visual language is a small Tailwind utility set defined in
  `src/index.css` (`btn`, `btn-primary`, `btn-danger`, `card`, `pill`,
  `input`, `label`, `table`). Use those before adding new ones.
- **The heading scale is `page-title` / `card-title` / `section-title`**
  (20 / 16 / 12px over 14px body). Tailwind's fontSize scale has no `md`
  step and `tailwind.config.js` never adds one, so `text-md` compiled to
  nothing — 64 section headings rendered at body size until this was
  fixed. `src/__tests__/typographyScale.test.ts` fails the build if any
  non-existent size step comes back. Full table:
  `docs/frontend/tailwind-utilities.md`.

## Deploy is automatic — but gated by a human reviewer

A merge to `main` runs CI (backend pytest + web vitest + `tsc -b` + `vite
build`); on green, the `deploy` job **pauses for a required human reviewer**
(GitHub Settings → Environments → `production` → Required reviewers). After
approval, GitHub Actions SSHes the VPS, `git reset --hard origin/main`, and
`docker compose up -d --build`. Migrations apply on backend container start.

There is **no staging environment.** Treat `main` accordingly: a destructive
migration goes straight to prod, so take a `pg_dump` first (see
`docs/deployment.md#backups`).

## Allow-listed external resource

`WebFetch(domain:www.trustedparts.com)` is allow-listed in
`.claude/settings.local.json` — it's the planned source for future
external part-attribute lookups by MPN. Mouser and DigiKey are the
currently shipped providers; their secrets live per-workspace, encrypted
at rest.
