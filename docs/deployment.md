# Production deployment

`parts.matescb.cz` runs on a single VPS as a docker-compose stack behind the
host's existing Apache 2.4 reverse proxy, with TLS issued + renewed by
`certbot --apache`. Day-to-day deploys are automated by GitHub Actions. This
document covers:

- [The day-to-day flow](#day-to-day-flow) — how a code change reaches prod.
- [Architecture](#architecture) — what's running where.
- [One-time bootstrap](#one-time-bootstrap) — how the VPS was set up.
- [CI/CD details](#cicd-details) — secrets, jobs, gating.
- [Operations](#operations) — logs, psql, alembic, env changes, rollback.
- [Backups](#backups).
- [Health endpoint](#health-endpoint) — response shapes for `GET /api/health`.

The dev compose (`docker-compose.dev.yml`) is unsuitable for production: it ships
uvicorn `--reload`, the Vite dev server, and will refuse to start without a
`SESSION_SECRET` set in the environment (no insecure default).

## Day-to-day flow

You make a change → push to `main` → it ships. There is no manual deploy.

```
  git push origin main
        │
        ▼
  GitHub Actions: .github/workflows/ci.yml
        ├─ backend-tests   (pytest, postgres:16 service container)
        ├─ web-build       (npm ci && npm run build)
        ├─ prod-validate   (compose config -q + buildx builds + nginx -t)
        └─ deploy          (only if all three ✅, only on push to main)
                  │
                  ▼ ssh deploy@vps
              cd /srv/stockmanager
              git fetch + reset --hard origin/main
              docker compose -f docker-compose.prod.yml \
                  --env-file .env.prod up -d --build
              docker image prune -f
                  │
                  ▼
              backend container starts:
                  alembic upgrade head        ← schema changes ship here
                  uvicorn app.main:app …
              web container is rebuilt fresh from sources.
```

Practical consequences:

- **Pull requests / feature branches** run all three non-deploy jobs
  (`backend-tests`, `web-build`, `prod-validate`). Use them as a pre-merge
  gate; nothing reaches prod until the branch is merged.
- **A new alembic migration** under `backend/alembic/versions/` ships
  automatically — no manual step. The backend container's CMD runs
  `alembic upgrade head` before uvicorn boots, so by the time the new
  workers serve traffic, the schema is at the new revision.
- **Restart window**: `docker compose up --build` recreates containers in
  place. There's a brief window where Apache returns 502 while uvicorn comes
  back up. Three mitigations reduce the impact (INFRA2-014):
  1. `stop_grace_period: 30s` + `--timeout-graceful-shutdown 25` on the
     backend: in-flight requests get up to 25 s to drain before uvicorn
     exits; Compose's 30 s SIGKILL deadline gives a 5 s safety margin.
  2. `ProxyPass … retry=2 timeout=30 connectiontimeout=5` on the Apache
     vhost: Apache retries the backend twice before surfacing the 502, and
     `Retry-After: 10` tells clients to back off rather than hammering.
  3. For long migrations use [Drain mode](#drain-mode-for-destructive-migrations)
     to show users a static maintenance page while the schema changes run.
- **Red CI** keeps prod on the previous version: the deploy job is gated
  on `needs: [backend-tests, web-build, prod-validate]` and won't start if
  any of them failed. GitHub emails on red.
- **Secrets / env changes don't go through CI.** `.env.prod` lives only on
  the VPS; rotating `SESSION_SECRET` or changing `CORS_ORIGINS` is an SSH
  task (see [Operations → Changing env vars](#changing-env-vars)).

## Architecture

```
  internet → :80/:443 (host Apache 2.4)
                       ├─ parts.matescb.cz → 127.0.0.1:8091
                       │                    │
                       │                    ▼
                       │              docker compose:
                       │                ├─ web   (nginx + Vite dist/)
                       │                │   └─ /api/* → backend
                       │                ├─ backend (uvicorn, 2 workers)
                       │                ├─ kicad-render (kicad-cli SVG sidecar)
                       │                └─ db (postgres:16-alpine)
                       └─ … other vhosts (icicle.cz, odbor.matescb.cz, …)
```

Only the `web` container publishes a host port, and only on loopback. Apache
fronts the public side — TLS, redirects, access logs. The web container's
nginx handles the `/api/*` → backend split internally so Apache only needs
one ProxyPass per app, matching the convention every other vhost on this
VPS already uses.

`kicad-render` is an internal-only sidecar that draws the CAD tab's 2D
symbol/footprint previews with `kicad-cli` (ADR-0032, `render/`). It is
stateless and **not** a backend startup dependency: the backend degrades to
a 503 "preview unavailable" if it is down. Its base is the official KiCad
image, so its first build on the VPS pulls ~a couple of GB once — budget for
that on the initial deploy of this change.

Files involved (all version-controlled):

- `docker-compose.prod.yml` — service definitions.
- `backend/Dockerfile` — Python 3.12 slim + `pip install -e .`.
- `render/Dockerfile` — the KiCad render sidecar (kicad-cli + a stdlib HTTP wrapper).
- `web/Dockerfile.prod` — multi-stage Vite build → nginx:alpine.
- `deploy/nginx-web.conf` — in-container nginx (SPA routing + `/api/` proxy).
- `deploy/parts.matescb.cz.conf` — canonical Apache vhost. The active file
  on the host (`/etc/apache2/sites-available/parts.matescb.cz.conf`) is a
  copy of this; the certbot-generated `…-le-ssl.conf` companion is **not**
  in the repo (it's owned by the renewal flow).
- `deploy/.env.prod.example` — template for `.env.prod`. The real
  `.env.prod` lives only at `/srv/stockmanager/.env.prod` on the VPS,
  chmod 600, owned by `deploy`.

## One-time bootstrap

This was done once on `vps` (root shell). It does not need to be repeated
unless you're rebuilding the host, or migrating to a fresh VPS.

### Prerequisites on the host

- Docker Engine 24+ with the compose plugin (`docker compose version`).
- Apache 2.4 with `mod_proxy`, `mod_proxy_http`, `mod_rewrite`, `mod_ssl`.
- `certbot` with the `python3-certbot-apache` plugin.
- DNS A record for `parts.matescb.cz` pointing at the VPS (`37.205.15.171`).

### Steps

1. **Create the deploy user with docker access.** CI logs in as this user
   and runs `docker compose up`; nothing else should run as them.

   ```bash
   useradd -m -s /bin/bash deploy
   usermod -aG docker deploy
   install -d -o deploy -g deploy -m 0755 /srv/stockmanager
   ```

2. **Generate the deploy user's SSH keypair.** This single keypair serves
   two purposes:
   - public key in `~/.ssh/authorized_keys` → GitHub Actions can SSH in
   - public key registered as a GitHub **Deploy Key** on the repo →
     `deploy` can `git fetch` from a private repo

   ```bash
   sudo -u deploy install -d -m 0700 /home/deploy/.ssh
   sudo -u deploy ssh-keygen -t ed25519 -f /home/deploy/.ssh/id_ed25519 \
       -N "" -C "github-actions@stockmanager"
   sudo -u deploy bash -c '
       cat /home/deploy/.ssh/id_ed25519.pub >> /home/deploy/.ssh/authorized_keys &&
       chmod 600 /home/deploy/.ssh/authorized_keys &&
       ssh-keyscan -t ed25519 github.com >> /home/deploy/.ssh/known_hosts
   '
   cat /home/deploy/.ssh/id_ed25519.pub
   ```

   Add the printed public key as a Deploy Key at
   <https://github.com/matescb/stockManager/settings/keys/new> (read-only —
   writes happen from inside GitHub, never from the VPS).

3. **Clone the repo over SSH.**

   ```bash
   sudo -u deploy git clone git@github.com:matescb/stockManager.git \
       /srv/stockmanager
   ```

4. **Seed `.env.prod`.** These secrets never enter CI.

   ```bash
   sudo -u deploy cp /srv/stockmanager/deploy/.env.prod.example \
                    /srv/stockmanager/.env.prod
   sudo -u deploy chmod 600 /srv/stockmanager/.env.prod
   # Rotate POSTGRES_PASSWORD (openssl rand -base64 24)
   # and  SESSION_SECRET   (openssl rand -hex 32)
   # CORS_ORIGINS is preset to https://parts.matescb.cz.
   ```

   Bootstrap `PASSWORD_PEPPER` exactly once and escrow the printed value
   alongside `SESSION_SECRET` before the first prod boot:

   ```bash
   sudo -u deploy make -C /srv/stockmanager bootstrap-pepper
   ```

5. **Bring up the stack.** The backend container's entrypoint runs
   `alembic upgrade head`, so a fresh DB migrates itself.

   ```bash
   cd /srv/stockmanager
   sudo -u deploy docker compose -f docker-compose.prod.yml \
       --env-file .env.prod up -d --build
   curl -fsS http://127.0.0.1:8091/api/health
   # 200 → {"data":{"status":"ok","db":"ok","uploads":"ok"},...}
   # 503 → structured body; see ## Health endpoint below
   ```

6. **Add the Apache vhost.**

   ```bash
   cp /srv/stockmanager/deploy/parts.matescb.cz.conf \
      /etc/apache2/sites-available/parts.matescb.cz.conf
   a2ensite parts.matescb.cz
   apache2ctl configtest && systemctl reload apache2
   curl -fsS -H "Host: parts.matescb.cz" http://127.0.0.1/api/health
   # 200 → {"data":{"status":"ok","db":"ok","uploads":"ok"},...}
   # 503 → structured body; see ## Health endpoint below
   ```

7. **Issue the TLS cert.** Certbot edits the :80 vhost in place to add a
   redirect to :443 and writes a sibling `parts.matescb.cz-le-ssl.conf`
   under `/etc/apache2/sites-available/`.

   ```bash
   certbot --apache -d parts.matescb.cz \
       --non-interactive --agree-tos -m matyas.skvor@gmail.com --redirect
   curl -fsS https://parts.matescb.cz/api/health
   # 200 → {"data":{"status":"ok","db":"ok","uploads":"ok"},...}
   # 503 → structured body; see ## Health endpoint below
   ```

   Renewal is automated by the certbot systemd timer that ships with the
   Debian package — verify with `systemctl list-timers | grep certbot`.

8. **Add GitHub Actions secrets** so the deploy job can reach the VPS:

   | Secret                | Value                                                                         |
   |-----------------------|-------------------------------------------------------------------------------|
   | `DEPLOY_HOST`         | `37.205.15.171`                                                               |
   | `DEPLOY_USER`         | `deploy`                                                                      |
   | `DEPLOY_SSH_KEY`      | full contents of `/home/deploy/.ssh/id_ed25519` (the **private** key)         |
   | `DEPLOY_HOST_FINGERPRINT` | `SHA256:...` from `/etc/ssh/ssh_host_ed25519_key.pub` on the VPS          |
   | `SENTRY_AUTH_TOKEN`   | Sentry auth token with `project:write` + `project:releases` scope            |
   | `SENTRY_ORG`          | Sentry organisation slug                                                      |
   | `SENTRY_PROJECT`      | Sentry project slug                                                           |

   Set them at <https://github.com/matescb/stockManager/settings/secrets/actions>.

   **Note (INFRA2-010):** `SENTRY_AUTH_TOKEN` must live only in GitHub Actions
   secrets. It must **not** appear in `.env.prod` or as a Docker build arg —
   doing so would embed it in the layer cache. The sourcemap upload runs in the
   `web-build` CI job, after `npm run build`, gated on push to `main`.

The next push to `main` triggers the first end-to-end automated deploy.

## CI/CD details

`.github/workflows/ci.yml`. Six jobs:

- **`lockfile-drift`** (SEC2-016) — installs `uv`, runs `uv lock --check`
  (fails if `pyproject.toml` diverges from `uv.lock`), and re-exports
  `requirements.lock` to detect stale hashes. Runs on every push and PR,
  before the heavier `backend-tests` job.
- **`pip-audit`** (SEC2-016) — scans `requirements.lock` with
  `pip-audit --require-hashes` for HIGH/CRITICAL CVEs. Depends on
  `lockfile-drift` so it always audits the verified-current set.
- **`backend-tests`** — postgres:16-alpine service container, `pip install -e ".[dev]"`, `pytest -q --tb=short`. Runs on every push and PR.
- **`web-build`** — `npm ci && npm run build`, followed on `push` to `main` by a Sentry sourcemap upload step (`npx @sentry/cli sourcemaps upload`). The build's `tsc -b` step also catches TypeScript errors. Runs on every push and PR; the sourcemap upload is gated on push to `main` only. `SENTRY_AUTH_TOKEN`, `SENTRY_ORG`, and `SENTRY_PROJECT` are GitHub Actions secrets used by the upload step — they must **not** appear in `.env.prod` or `docker-compose.prod.yml` build args (INFRA2-010).
- **`prod-validate`** (INFRA2-012) — validates the prod artefacts that the two test jobs above don't exercise: (1) `docker compose -f docker-compose.prod.yml config -q` catches YAML/schema/variable errors in `docker-compose.prod.yml` (including the single-line JSON-array `command:` form that previously broke in production); (2) `docker buildx build` of `backend/Dockerfile` and `web/Dockerfile.prod` catches Dockerfile regressions; (3) `docker run nginx:alpine nginx -t` lints `deploy/nginx-web.conf`. Uses a throw-away CI env file derived from `deploy/.env.prod.example` — no real secrets are required. Runs on every push and PR.
- **`deploy`** — gated on `github.event_name == 'push' && github.ref == 'refs/heads/main'` and the quality gates listed in `deploy.needs`. Verifies the VPS ED25519 host-key fingerprint, then uses raw `ssh` with strict ED25519 host-key checking to run the deploy script. Concurrency-grouped on `ci-refs/heads/main` with `cancel-in-progress: false` so consecutive pushes queue rather than abort an in-flight `docker compose up --build`.

At the start of the remote deploy script, before maintenance mode, the
pre-deploy dump, or container changes, the job hard-resets to `origin/main` and
fail-closes if `.env.prod` or `PASSWORD_PEPPER` is missing:

```bash
set -euo pipefail
cd /srv/stockmanager
git fetch --quiet origin main
git reset --hard origin/main
test -f .env.prod
# PASSWORD_PEPPER must be set and must not be the template placeholder.
```

`git reset --hard` (rather than `pull`) means the deploy is always exactly
the tip of `origin/main`, even if some prior failed deploy left the working
tree dirty. The later deploy steps enable maintenance mode, take the
pre-deploy backup, run `docker compose up -d --build`, prune images, and poll
the public health endpoint.

The deploy job pins the VPS ED25519 host key with the
`DEPLOY_HOST_FINGERPRINT` GitHub Actions secret. It scans only the ED25519 host
key and verifies the scanned `SHA256:...` fingerprint against the secret before
authentication. The actual deploy connection then uses that verified
`known_hosts` file with `StrictHostKeyChecking=yes`,
`GlobalKnownHostsFile=/dev/null`, and `HostKeyAlgorithms=ssh-ed25519`. No ECDSA
host key is scanned or passed through a second trust path. If the VPS host key
rotates (rebuild, key regeneration), capture the new ED25519 value on the host
with
`ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub`, verify it from a separate
trusted network, and update the secret before the next deploy. See
[`docs/runbooks/secret-rotation.md`](runbooks/secret-rotation.md).

### Action SHA pins

All third-party actions are SHA-pinned in `ci.yml`, with a comment recording
the human-readable tag the SHA was resolved from. Bump them with:

```bash
gh api repos/actions/checkout/git/refs/tags/v4 --jq .object.sha
gh api repos/actions/setup-python/git/refs/tags/v5 --jq .object.sha
gh api repos/actions/setup-node/git/refs/tags/v4 --jq .object.sha
```

Replace the SHA in the `uses:` line; keep the tag in the trailing comment.
Pin-bumps are normal-stream PRs (no special review gate); only bump on a
genuine version intent.

### Required status checks

Even though the `backend-tests`, `web-build`, and `prod-validate` jobs run
on every PR (`pull_request:` trigger), GitHub will still let a contributor
merge a red PR unless branch protection is configured. To make the gate
load-bearing:

1. GitHub UI → Settings → Branches → Branch protection rules → Add rule.
2. Branch name pattern: `main`.
3. Tick **Require status checks to pass before merging** and pick
   `backend-tests`, `web-build`, and `prod-validate` from the list (they
   only appear after their first successful run).
4. Optional: tick **Require branches to be up to date before merging**
   if you want a fresh-rebase requirement on top.

Without this, a PR with a red `backend-tests` check is still mergeable
via the normal GitHub UI — the auto-deploy then ships a known-broken
build to prod. Pin via this rule once and forget. (Recorded as part of
TEST-014 / issue #116; the `tests/test_ci_workflow.py` regression test
asserts the workflow shape but cannot configure repo settings.)

### Gate deploys behind a human reviewer

The `deploy` job has `environment: production` set. This gates every prod
deploy behind GitHub's environment protection rules. **This protection is
part of the shipped configuration** — it is not optional.

To configure (one-time setup if the environment was not already created):

1. GitHub UI → Settings → Environments → New environment → name `production`.
2. Add a **Required reviewers** rule and list the maintainer account
   (`matescb`). Add further accounts if the project gains contributors.
3. Optional but recommended: set a **Wait timer** of 5 minutes so a
   compromised push cannot be self-approved before the maintainer notices.

After this, every push to `main` that passes CI will pause at the deploy
step and email the listed reviewers. Approving the run resumes the SSH
deploy. Rejecting it (or letting it time out) leaves the current prod
containers untouched.

To add a reviewer later: GitHub UI → Settings → Environments →
`production` → Edit → add the account under "Required reviewers".

### SSH key rotation

The `DEPLOY_SSH_KEY` GitHub Actions secret gives the CI runner SSH access
to the VPS as the `deploy` user (who is in the `docker` group). Rotate it
on a schedule (recommended: every 6 months) or immediately after any
suspected credential compromise or contributor offboarding.

1. On the VPS, generate a new key pair:
   ```bash
   ssh-keygen -t ed25519 -f /tmp/deploy_new -N ""
   ```
2. Append the new public key to the authorised keys file:
   ```bash
   cat /tmp/deploy_new.pub >> /home/deploy/.ssh/authorized_keys
   ```
3. Update the GitHub secret:
   GitHub UI → Settings → Secrets and variables → Actions →
   `DEPLOY_SSH_KEY` → Update → paste the contents of `/tmp/deploy_new`
   (the private key).
4. Trigger a deploy (e.g. push a no-op commit to `main`). Verify it
   succeeds end-to-end via the health gate.
5. Remove the **old** public key from `authorized_keys` on the VPS.
6. Shred the temporary key files:
   ```bash
   shred -u /tmp/deploy_new /tmp/deploy_new.pub
   ```

## Operations

- **Secret rotation** — see [`docs/runbooks/secret-rotation.md`](runbooks/secret-rotation.md) for per-secret playbooks, cadence guidance, and the multi-step `WORKSPACE_SECRETS_KEY` dual-key transition procedure.

All commands below assume you're SSH'd into the VPS. If you don't have a
shell alias, `ssh root@37.205.15.171` works. Use `sudo -u deploy` on the
docker-compose commands so they run as the same user CI uses (avoids
"dubious ownership" git warnings and stray root-owned volume files).

### Tail logs

```bash
cd /srv/stockmanager
sudo -u deploy docker compose -f docker-compose.prod.yml logs -f backend
sudo -u deploy docker compose -f docker-compose.prod.yml logs -f backend-cron
sudo -u deploy docker compose -f docker-compose.prod.yml logs -f backend-cron-alerts
sudo -u deploy docker compose -f docker-compose.prod.yml logs -f backend-cron-sessions
sudo -u deploy docker compose -f docker-compose.prod.yml logs -f backend-cron-printing
sudo -u deploy docker compose -f docker-compose.prod.yml logs -f backend-cron-datasheets
sudo -u deploy docker compose -f docker-compose.prod.yml logs -f web
```

### Backend periodic jobs

Five cron sidecars run allow-listed backend CLI jobs:

- `backend-cron` runs `sourcing-cache-sweep` once per hour.
- `backend-cron-alerts` runs `sourcing-alerts-evaluate` every 15 minutes.
- `backend-cron-sessions` runs `session-purge` and `password-reset-purge`
  hourly by default.
- `backend-cron-printing` runs `print-dispatch` every 60 seconds and
  `print-job-reconcile` every 5 minutes, in two parallel subshell loops.
- `backend-cron-datasheets` runs `datasheet-backfill` hourly by default
  (`DATASHEET_BACKFILL_INTERVAL_SECONDS`; `0` disables it and parks the loop
  on `sleep infinity`, which still reports healthy). It is the **only** cron
  sidecar that mounts the `uploads` volume — it writes fetched datasheet PDFs
  into the content-addressed asset store. See ADR-0033. After the datasheets
  the same run downloads up to `DOCUMENT_BACKFILL_BATCH_SIZE` (default 10;
  `0` turns just this half off) queued part documents — DigiKey application
  notes / PCNs / manuals and agent-requested PDFs (ADR-0036). Neither half
  starts a fetch after 500 s, so a run stays inside `timeout 600`. What is
  waiting and why it failed:
  `SELECT origin, kind, status, failure_code, count(*) FROM part_datasheets
  GROUP BY 1,2,3,4;`

Each sidecar invokes `python -m app.cli.run_job <job-name>` and sleeps after
completed runs, so a slow job delays that job's next start instead of
overlapping it. Source: `docker-compose.prod.yml:185-340`,
`backend/app/cli/run_job.py:124-183`.

The sourcing cache job opens a backend DB session and sweeps expired
TrustedParts cache rows by workspace-scoped deletes. Source:
`backend/app/cli/run_job.py:68-122`,
`backend/app/domain/sourcing/cache.py:83-97`.

Run it manually on the VPS:

```bash
cd /srv/stockmanager
sudo -u deploy docker compose -f docker-compose.prod.yml --env-file .env.prod \
    exec backend python -m app.cli.run_job sourcing-cache-sweep
```

Run it outside Docker against a local configured backend DB:

```bash
cd backend
uv run python -m app.cli.run_job sourcing-cache-sweep
```

The two printing jobs behave the same way, and both are safe to run by hand
while printing is disabled: `print-dispatch` returns 0 without opening a
socket when `PRINT_HOST` is empty, and `print-job-reconcile` never touches the
printer at all (it is pure DB bookkeeping, so it stays enabled either way and
resolves jobs orphaned in `sent` even after printing is turned back off).

### Operator-run jobs

Ten jobs in the same registry are **not** scheduled and must never be given a
sidecar: they change data on a judgement call, so a human runs them, reads the
report, and then decides. They take `--apply` (default is a dry run), an
optional `--workspace <uuid>`, and an optional `--report <path>`. Six of them
read flags of their own — `part-rename` (`--include-free`, `--strip-role`),
`provider-refresh` (`--limit`, `--only-uncategorized`,
`--link-missing-providers`, `--include-unlinked`, `--only-unlinked`,
`--sleep-ms`), `cad-wire` (`--adopt-name-held`), `symbol-collapse`
(`--archive-orphans`), `footprint-collapse` (`--tolerance-mm`,
`--trust-stock-names`) and `footprint-dedupe` (`--symbols`); passing one to any
other job is a usage error rather than a flag quietly ignored.

**Parametric CAD rollout order.** The CAD jobs build on each other, so on a
workspace they run in this order, each as dry run → CSV to the owner →
`pg_dump` → `--apply` before the next one starts:

1. `category-seed` (after `spec-normalize` has been run once, see below)
2. `scripts/cad_canonical_seed.py --apply` on the owner's PC, then `cad-wire`
3. `category-refine`
4. `spec-normalize` again, so the moved parts' specs pick up their leaf's schema
5. `symbol-collapse`
6. `footprint-collapse`
7. `footprint-dedupe` (then `footprint-dedupe --symbols`)
8. `part-rename --strip-role`

Full procedure with the rollback for each step:
[`runbooks/parametric-cad-rollout.md`](runbooks/parametric-cad-rollout.md).

| Job | What it changes | Report |
|---|---|---|
| `category-seed` | Creates the missing categories of the 28-row seed tree per workspace — passives with their sub-classes, plus ICs, Connectors, Crystals & Oscillators, Fuses, Switches, Transformers and Mechanical — and fills KiCad metadata that was never set. Never renames, re-parents or overwrites. | CSV: `workspace_id, workspace_name, path, action, category_id, detail` |
| `category-refine` | Moves each active part filed directly under a seed root (Capacitors, Diodes, Inductors, Transistors) into the seed leaf its stored description and canonical specs name — `CAP CER`/an X7R `dielectric` → Ceramic, `CAP ALUM` → Electrolytic, a `vz` row → Zener, `FERRITE BEAD` → Ferrite bead, `MOSFET N-CH` → MOSFET N. Moves only when every piece of evidence agrees on one leaf; an ambiguous or unmatched part stays and is listed with the reason. Never touches a part filed below the root, creates no category (a missing leaf says "run category-seed first"). One audit row per moved part. `--apply` requires `--report`; undo by setting `category_id` back to the `before` path. | CSV: `workspace_id, part_id, part_name, mpn, action, before, after, rule, reason`; `action` is `would_move`/`moved`/`stayed`, then `no_package` rows: the gap list of parametric-class parts (resistor, capacitor, inductor, diode, LED, fuse, crystal; after the moves) with no `package` spec |
| `cad-wire` | For each category in `backend/app/domain/categories/data/cad_canonical_wiring.toml`, sets `default_symbol_id` to the hosted symbol with its class's canonical name and creates the category's own `category_package_footprints` rows from the class's footprint list (per class: a capacitor category never gets a resistor footprint). Fills NULLs and missing rows only; a value pointing elsewhere is `kept`. A canonical name held by a non-canonical hosted entry is `name_held` and not wired unless `--adopt-name-held`. One audit row per changed category. Run after `scripts/cad_canonical_seed.py` has uploaded the entries. | CSV: `workspace_id, category, class, kind, package, entry, action, reason`; `action` is `would_set`/`set`/`unchanged`/`kept`/`missing`/`name_held`/`no_category` |
| `symbol-collapse` | Clears `part_eda.symbol_id` where the symbol came from a vendor zip and the part's category has a non-empty `default_symbol_ref`, so one `Device:R` replaces one symbol per part. In a category with a hosted default symbol it also clears plain passive symbols (manual or vendor) whose pins match the default; polarised and non-polarised never mix, and refused parts are listed as `kept`. `--archive-orphans` archives (never deletes) hosted symbols no part and no category references. `--apply` requires `--report`: the CSV's `symbol_id` is the only record of what each part had. Details: [`domain/categories.md`](domain/categories.md#symbol-collapse). | CSV: `workspace_id, workspace_name, part_id, part_name, category, symbol_id, symbol_name, symbol_source, before, after, rule, action, detail`; orphans as `rule=orphan` rows |
| `footprint-collapse` | Clears a part's own footprint (`part_eda.footprint_id` or `footprint_ref_external`) where its `package` spec resolves through a category package map (ADR-0037), so the canonical footprint takes over. Only where the pads agree: a pad count or numbering difference, or a pad size or position delta above `--tolerance-mm` (default 0.15), is flagged and left alone. An external stock ref has no geometry here and is flagged unless `--trust-stock-names` and its entry name matches the mapped footprint. A polarised two-pad part (diode, LED, electrolytic, tantalum category, or a polarised symbol) is flagged unless its own symbol puts the cathode/+ on pin 1, as the canonical footprint's silkscreen does; a part with no own symbol, or a `Device:` one, passes. Requires `--report` with `--apply`. Undo: restore the reported `old_footprint` per part. | CSV: `workspace_id, workspace_name, part_id, part_name, category, package, old_footprint, old_kind, old_footprint_id, new_footprint, geometry, pads_old, pads_new, max_pad_size_delta_mm, max_pad_position_delta_mm, stale_model_placements, stale_pin_pad_acceptances, action, detail` |
| `footprint-dedupe` | Groups active hosted footprints whose geometry signature (pads: number, type, shape, size, position, drill, layers, roundrect ratio, chamfer and trapezoid delta at 0.01 mm, plus non-pad copper and zones; pad order normalised, the footprint's own frame — origin, orientation, mirroring — is NOT, because a board keeps a footprint's anchor and rotation), 3D model reference and class are all equal. A capacitor and a resistor footprint are never one group. Twins are listed as `skipped` and left alone when no class noun says what they are (no category, or only a root like `Passives`), when two of them are `canonical`, when their KiCad names state different classes, or when they are a polarised two-pad land pattern (diode, LED, electrolytic, tantalum: which pad the silkscreen marks is not compared). Each group keeps the `canonical` entry, else the one most parts use; parts (`part_eda`), package maps and footprint pin/pad acceptances are repointed to it and the rest are archived (restorable, never deleted). `--symbols` does the same for symbols (pins: number, name, type, unit, style and position, the `Reference` prefix, and the body drawing — so `C` / `C_Polarized` and `D` / `D_Schottky` / `D_Zener` / `LED` stay apart), repointing `part_eda.symbol_id` and category default symbols; symbol pin/pad acceptances are listed as `stale`. `--apply` requires `--report`: the `repoint` rows are the only record of which reference pointed at which duplicate. Undo: restore the archived entries and set the reported references back. | CSV: `workspace_id, workspace_name, kind, group, class, models, role, entry_id, entry_name, entry_source, parts_using, target_type, target_id, target_name, action, detail` (role `keeper`, `duplicate`, `repoint` or `skipped`) |
| `model-placement-fit` | Fills `eda_footprint_models.placement` where it is NULL and the footprint's own bytes don't already place the model, with a placement fitted from the STEP's geometry — so a CAD-tab-linked model stops being appended at the identity (standing on edge, half inside the board, for a Y-up SnapEDA STEP). WRLs copy their STEP sibling. A dry run writes no preview-cache file. Undo: set `placement` back to NULL for the reported link rows. | CSV: `workspace_id, footprint_id, footprint, datafile_id, model, action, detail, placement` |
| `part-rename` | Renames parts to the convention in [`docs/domain/parts.md`](domain/parts.md#naming-convention) — a spec-rendered value behind the category's class letter (`R 10 kΩ 1% 0603`), else the MPN. Text the rename would overwrite is parked in the part's `alias` custom field. | CSV: `workspace_id, part_id, mpn, old_name, new_name, class, alias_written, old_name_preserved_in, skip_reason` |
| `spec-normalize` | Re-keys the provider `custom_fields` rows that pre-date the spec schema (ADR-0034) onto their canonical key with a parsed value and a `value_num` sidecar, archives customs codes and `-` placeholders, stamps `provider`, and files uncategorized parts from the provider's taxonomy. A one-off backfill, not a recurring cleanup. | CSV: `workspace_id, part_id, mpn, action, key, old_key, provider, old_value, new_value, category_path`, plus counts per workspace and the raw keys the schema had no alias for |
| `provider-refresh` | Re-runs the provider MPN lookup for every active, linked part with an MPN and writes back what the providers answer now, through the same service the refresh route uses. Drives the part columns on the primary tier, fills a NULL category, normalises the specs, fetches missing assets. Requires an exact MPN match; `--link-missing-providers` adds SECONDARIES only and never promotes a primary. Reads flags of its own: `--limit N`, `--only-uncategorized`, `--link-missing-providers`, `--sleep-ms MS`. | CSV: `workspace_id, part_id, mpn, provider, tier, action, part_columns_changed, specs_added, specs_updated, specs_restored, specs_removed, category_before, category_after, assets_fetched, assets_would_fetch, error`, plus counts per provider per workspace and the raw keys the schema had no alias for |

The report goes to **stdout** and the logging to **stderr**, so redirecting
gives a clean CSV:

```bash
cd /srv/stockmanager
sudo -u deploy docker compose -f docker-compose.prod.yml --env-file .env.prod \
    exec -T backend python -m app.cli.run_job category-seed --dry-run > seed.csv
```

`--report <path>` writes the same CSV to a file inside the container instead,
which is the better option when the job is long enough that you would rather
not hold the SSH session open. The file is written on a dry run too — the
report is the whole deliverable of one — and its parent directories are
created if missing.

A dry run ends in ROLLBACK, not COMMIT (`run_job.py`), which is the second of
two guards — the jobs also plan without writing. `--apply` commits and writes
one `audit_log` row per changed workspace. Take a `pg_dump` first anyway
(see [Backups](#backups)); there is no staging environment.

None of them is on a heartbeat: they have no cadence to be late for, so
`--check-heartbeat` reports them healthy and they write no heartbeat file. A
`--workspace` naming no workspace exits 2 rather than printing an empty
report.

Scheduled jobs with no interval setting (the fixed compose sleep loops:
`sourcing-cache-sweep`, `sourcing-alerts-evaluate`, `print-dispatch`,
`print-job-reconcile`) are judged by heartbeat age alone against
`--heartbeat-max-age-seconds`; only an interval of `0` reads as disabled. So
`--check-all-heartbeats` can be given every registered job name without
raising.

`provider-refresh` is the one job that spends a metered external resource —
DigiKey and Mouser free tiers sit near 1,000 calls a day — so it sleeps between
calls (750 ms by default) and **stops at exit 3** when a provider reports it is
out of quota, having committed everything it finished and written the CSV.
Exit 3 is neither 0 nor 2 on purpose: a wrapper can tell "stopped, re-run
later" from a clean finish and from a usage error. Read
[`runbooks/provider-refresh.md`](runbooks/provider-refresh.md) before running
it, and start with `--limit`.

Passing `--apply`, `--workspace` or `--report` to a *scheduled* job exits 2
rather than being ignored. Details and the seed's exact rules:
[`docs/domain/categories.md`](domain/categories.md).

**Order matters for `category-seed --apply`.** The `value_template` it
installs renders a KiCad Value from the part's canonical specs, and a partial
render still beats the part name — so a passive that has a `package` spec but
no `resistance` yet would show `0603` on the schematic. Run the
`spec-normalize` backfill to completion first.

**`spec-normalize` additionally refuses `--apply` without `--report`.** It
rewrites values in place, so the CSV is the only record of what they were and
the rollback procedure reads it. The report file is written `0600`, in a
`0700` directory if the job has to create one, because it names every part,
key and value in the workspace.

```bash
cd /srv/stockmanager
sudo -u deploy docker compose -f docker-compose.prod.yml --env-file .env.prod \
    exec backend python -m app.cli.run_job spec-normalize \
    --dry-run --report /tmp/spec-normalize.csv
sudo -u deploy docker compose -f docker-compose.prod.yml --env-file .env.prod \
    exec -T backend cat /tmp/spec-normalize.csv > ~/spec-normalize.csv
```

`/tmp` inside the `backend` container is writable by the `appuser` the image
runs as and is not a mounted volume, so the file goes away with the container
— copy it out before the next deploy. Do **not** write it under
`/data/uploads`: that is the `uploads` volume, and an operator report has no
business in the content-addressed asset store. Read the CSV, take a
`pg_dump`, then re-run the same command with `--apply`; the job is
idempotent, so a second `--apply` reports zero changes. Full procedure:
[spec-normalize runbook](runbooks/spec-normalize.md).

**`part-rename` also refuses `--apply` without `--report`**, for the same
reason: it rewrites `parts.name` in place. Most renamed parts keep their old
name in the `alias` custom field, but one renamed off its own MPN does not, so
the CSV is the record.

Two rules keep it from destroying text, and both show up in the report rather
than being decided silently:

- **A free-text name is reported but not renamed.** It is the one class an
  import never produced, so it is presumed deliberate. Those rows come back
  with `skip_reason=free_excluded`; re-run with `--include-free` to convert
  them once you have read which parts they are.
- **A part that already has an `alias` is skipped**, because `uq_cf_unique`
  allows one row per key and the old text would have nowhere to go
  (`skip_reason=alias_conflict`). The exception is a name that merely repeated
  the part's `description`: that is renamed anyway and reported as
  `old_name_preserved_in=description`, which is weaker than an alias since a
  provider refresh can rewrite that column.

```bash
cd /srv/stockmanager
sudo -u deploy docker compose -f docker-compose.prod.yml --env-file .env.prod \
    exec backend python -m app.cli.run_job part-rename \
    --dry-run --report /tmp/part-rename.csv
sudo -u deploy docker compose -f docker-compose.prod.yml --env-file .env.prod \
    exec -T backend cat /tmp/part-rename.csv > ~/part-rename.csv
```

**`part-rename --strip-role`** renames names that carry a project role (`1M 1% - Return-node bias`) to the template name or the MPN, keeps the old name as the part's `alias` and appends the role to its notes. Read every `review` row: those are left alone and are for the owner to rename by hand. Same dry run, CSV, `pg_dump`, `--apply` sequence, with `--strip-role` on both runs. Rules: [no project roles in names](domain/parts.md#no-project-roles-in-names).

Read `old_name_preserved_in` on every row before `--apply`: `none` on a
renamed row would mean text going nowhere, and there is no such case by
construction, so one in the file is a bug rather than a decision.

**Run it after `spec-normalize`.** Until the provider spec rows carry canonical
keys, no category template renders and almost every part is proposed for its
MPN — reported as `template_unrenderable`. That is a correct outcome, not a
failed run, and re-running afterwards renames those parts the rest of the way.
A second run over already-converted parts reports zero.

**One follow-on to know about.** BOM import matches an unmatched row against
`parts.name` as its last resort (`domain/projects/bom_import.py::_match_part`,
step 5). A BOM whose only identifying column is the old name will stop matching
a renamed part and auto-create a duplicate instead. The old name is on the part
as its `alias`, so search still finds it; re-map that BOM to the MPN column, or
check the parts list for duplicates after the first import following a rename.

### Label printer connectivity

**Everything in this section is a MANUAL, one-time VPS + warehouse-host
procedure. None of it is automated by the deploy job.** Until a human
completes it and sets `PRINT_HOST` (and lists the operator's workspaces in
`PRINT_WORKSPACE_IDS`), printing is simply disabled: the print
service fails closed with `PrinterUnreachable`, `print-dispatch` no-ops, and
`backend-cron-printing` stays healthy. Nothing breaks on deploy.

The cab SQUIX printer lives on the warehouse LAN (`192.168.1.249:9100`) and is
not routable from this VPS. The sibling **skladVA** project already solved
this; its notes are the reference architecture and should be read first —
`deploy/printer-tunnel.md` in the sibling checkout (`/mnt/data/WORK/sklad`),
plus its two systemd units there (`deploy/systemd/skladva-printer-tunnel.service`,
`deploy/systemd/skladva-printer-bridge.service`). The chain, unchanged:

```
backend container ──▶ <docker bridge gateway>:9100   (host side)
                       └ socat relay ──▶ 127.0.0.1:9100   (VPS loopback)
                                          └ reverse-SSH tunnel ──▶ warehouse host
                                                                   └▶ 192.168.1.249:9100 (printer)
```

The VPS keeps `gatewayports no`, so the tunnel binds VPS loopback only; the
socat relay bound to a private docker bridge gateway is what makes it
reachable from a container. No inbound port is opened towards the printer.

**The one delta for stockManager.** skladVA's tunnel and socat bridge are
already running on this VPS, but they are scoped to *its* network: socat binds
`172.27.0.1` (the `skladva-net` gateway) and the ufw rule allows only
`172.27.0.0/16`. stockManager's compose stack sits on its own bridge network
(`stockmanager_default`, a different auto-assigned subnet), so its containers
can neither reach that bind address nor pass that ufw rule. Before
`PRINT_HOST` can be set, this stack needs **either** its own socat bind on the
`stockmanager_default` gateway **or**, if you re-bind socat somewhere both
stacks can reach, its own ufw allow rule for the `stockmanager_default`
subnet. Reusing skladVA's rule verbatim will not work.

Manual steps, in order:

1. **Warehouse host — reverse-SSH tunnel.** Already running for skladVA; one
   tunnel serves both stacks because it terminates on VPS loopback. Verify
   with `systemctl status skladva-printer-tunnel` on the warehouse host. If
   it is down, printing fails for both apps.

2. **VPS — find this stack's gateway and subnet.**

   ```bash
   docker network inspect stockmanager_default \
       --format '{{ (index .IPAM.Config 0).Subnet }} {{ (index .IPAM.Config 0).Gateway }}'
   ```

   Both values are assigned by docker and change if the network is destroyed
   and recreated. Everything below refers to them as `<subnet>`/`<gateway>`.

3. **VPS — second socat bind (root).** The unit is checked in:
   `deploy/systemd/stockmanager-printer-bridge.service` (modelled on
   skladVA's `skladva-printer-bridge.service`; only the bind address
   differs). It reads the bind address from an env file so the unit itself
   needs no editing, and refuses to start without it:

   ```bash
   apt-get install -y socat   # already present if skladVA's bridge runs
   install -d -m 0755 /etc/stockmanager
   echo "SM_PRINTER_BRIDGE_BIND=<gateway>" > /etc/stockmanager/printer-bridge.env
   install -m 0644 /srv/stockmanager/deploy/systemd/stockmanager-printer-bridge.service \
       /etc/systemd/system/
   systemctl daemon-reload
   systemctl enable --now stockmanager-printer-bridge
   ```

4. **VPS — ufw rule for this stack's subnet (root).**

   ```bash
   ufw allow from <subnet> to any port 9100 proto tcp \
       comment "stockManager container -> printer bridge"
   ```

5. **App config + redeploy.**

   ```bash
   # /srv/stockmanager/.env.prod
   PRINT_HOST=<gateway>
   PRINT_PORT=9100
   # The workspaces allowed to use this printer (comma-separated ids; GET
   # /api/workspaces/current shows yours). Empty = none. Signup is open, so
   # never "*" in prod: that hands the printer and its rolls to every signup.
   PRINT_WORKSPACE_IDS=<workspace id>[,<workspace id>…]
   ```

   ```bash
   cd /srv/stockmanager
   sudo -u deploy docker compose -f docker-compose.prod.yml --env-file .env.prod \
       up -d backend backend-cron-printing
   ```

6. **Verify** from inside the backend container (`Y-000000N` means online and
   idle):

   ```bash
   sudo -u deploy docker compose -f docker-compose.prod.yml --env-file .env.prod \
       exec backend python -c "import socket; from app.core.config import settings; \
   s=socket.create_connection((settings().PRINT_HOST, settings().PRINT_PORT), timeout=6); \
   s.sendall(b'\x1bs'); print(s.recv(9).decode())"
   ```

7. **Tell the app which roll is loaded.** The printer holds one roll; set it
   in the app (`PUT /api/printing/media`, see
   [api/printing](api/printing.md#media-keys)) so a batch for the other roll
   waits instead of printing onto the wrong labels. Leaving it unset prints
   everything, as before. Switching rolls day-to-day:
   [runbooks/label-printer](runbooks/label-printer.md).

To disable printing again, set `PRINT_HOST=` (empty) and redeploy. Queued jobs
stay queued rather than being failed against a sink that is gone, and
`print-job-reconcile` keeps clearing anything stuck in `sent`.

If the docker network is ever destroyed and recreated, its subnet and gateway
may change — redo steps 2, 3, and 4, and update `PRINT_HOST`.

### psql shell

The `$POSTGRES_USER` / `$POSTGRES_DB` variables must expand **inside the
container**, not in your host shell (where they are almost certainly unset).
Use `sh -c '...'` with single quotes so the shell that receives the command
is the one inside the container, where those variables are already set by
the postgres image:

```bash
cd /srv/stockmanager
sudo -u deploy docker compose -f docker-compose.prod.yml --env-file .env.prod \
    exec db sh -c 'exec psql -U "$POSTGRES_USER" "$POSTGRES_DB"'
```

Or use the helper script (handles the single-quoting and `sudo -u deploy`
for you):

```bash
sudo /srv/stockmanager/deploy/db-shell.sh
```

### Ad-hoc alembic command

The autodeploy already runs `alembic upgrade head` on container start, so
this is for inspection / one-off ops, not normal upgrades.

```bash
cd /srv/stockmanager
sudo -u deploy docker compose -f docker-compose.prod.yml --env-file .env.prod \
    exec backend alembic current
sudo -u deploy docker compose -f docker-compose.prod.yml --env-file .env.prod \
    exec backend alembic history
```

### Debugging compose env safely

To inspect what environment variables a running container actually received
without printing the raw `.env.prod` file (which contains secrets):

```bash
# Show all env vars in the backend container — safe to read on screen
sudo -u deploy docker inspect stockmanager-backend-1 \
    | jq '.[0].Config.Env'
```

Since INFRA2-005 the backend container receives discrete `POSTGRES_*`
variables and assembles `DATABASE_URL` at runtime.  The password therefore
appears only in `POSTGRES_PASSWORD`, not inside a `DATABASE_URL=…` string.

To preview what compose *would* interpolate into a compose file without
actually starting containers, use `--no-interpolate`:

```bash
# Print the final compose YAML with all variable substitutions applied
sudo -u deploy docker compose -f docker-compose.prod.yml \
    --env-file .env.prod config

# Print the *un-interpolated* compose YAML (shows ${VAR} placeholders)
sudo -u deploy docker compose -f docker-compose.prod.yml config \
    --no-interpolate
```

`--no-interpolate` is useful when you want to audit which variables are
wired without accidentally leaking their values into terminal scroll-back.

### Changing env vars

`.env.prod` is **not** in git and **not** in CI — it lives only at
`/srv/stockmanager/.env.prod`. To change it:

```bash
sudo -u deploy $EDITOR /srv/stockmanager/.env.prod
cd /srv/stockmanager
sudo -u deploy docker compose -f docker-compose.prod.yml --env-file .env.prod \
    up -d   # recreate affected services in place
```

`SESSION_SECRET` rotation invalidates all existing sessions (everyone gets
logged out). `POSTGRES_PASSWORD` cannot be changed by editing the env file
alone after the `db_data` volume is initialised — you have to `ALTER USER`
inside postgres first, then update the file. `CORS_ORIGINS` and the like
take effect on the next backend restart.

### Rollback

The CI deploy script is `git reset --hard origin/main`, so a rollback is a
revert commit on `main` — push it, and CI redeploys to the rolled-back
state automatically. For an emergency manual rollback when CI is broken:

```bash
sudo -u deploy git -C /srv/stockmanager fetch --quiet origin main
sudo -u deploy git -C /srv/stockmanager reset --hard <known-good-sha>
cd /srv/stockmanager
sudo -u deploy docker compose -f docker-compose.prod.yml --env-file .env.prod \
    up -d --build
```

Note that **alembic migrations don't auto-roll-back**. If the bad commit
included a destructive migration, restore from the pre-deploy `pg_dump`
written by [`deploy/predeploy-dump.sh`](../deploy/predeploy-dump.sh) (see
[Backups](#backups) for layout). The pre-deploy dump is age-encrypted, so
the restore pipeline is the same as for the nightlies — bring the private
key onto the VPS temporarily, decrypt, restore, then `shred -u` the key:

```bash
sudo /srv/stockmanager/deploy/db-restore.sh /tmp/backup-key.txt \
    /srv/backups/stockmanager/pre-deploy-<ts>-<sha>.sql.gz.age
shred -u /tmp/backup-key.txt
```

Treat any irreversible migration as a release-management decision: take a
dump first, ship in business hours.

Always use `docker compose -f docker-compose.prod.yml` explicitly on the VPS —
the repo no longer has a bare `docker-compose.yml` default, so muscle-memory
`docker compose up -d` without a `-f` flag will error rather than silently
start the dev stack.

### Wrapper scripts in deploy/

Two helper scripts live in `deploy/` to make the common ops tasks
less error-prone:

| Script | Purpose |
|--------|---------|
| `deploy/db-shell.sh` | Open an interactive `psql` session inside the running `db` container. Reads credentials from `.env.prod` so they never expand in the host shell. |
| `deploy/db-restore.sh` | Decrypt and restore a `pg_dump` backup (works for both nightly `db-*.sql.gz.age` and pre-deploy `pre-deploy-*.sql.gz.age` files — same `age | gunzip | psql` pipeline). Prompts for confirmation before overwriting. |

Both scripts are designed to be run as root from anywhere on the VPS:

```bash
sudo /srv/stockmanager/deploy/db-shell.sh
sudo /srv/stockmanager/deploy/db-restore.sh /path/to/key.txt /path/to/db-YYYY-MM-DD.sql.gz.age
```

### Apache vhost edits

If the canonical template at `deploy/parts.matescb.cz.conf` ever changes,
re-deploy doesn't automatically apply it (Apache config lives under
`/etc/apache2/`, not in the compose stack). Sync it manually:

```bash
cp /srv/stockmanager/deploy/parts.matescb.cz.conf \
   /etc/apache2/sites-available/parts.matescb.cz.conf
apache2ctl configtest && systemctl reload apache2
```

The `…-le-ssl.conf` companion file (`deploy/parts.matescb.cz-le-ssl.conf`)
is canonical in this repo and must also be copied to
`/etc/apache2/sites-available/` after any edit:

```bash
cp /srv/stockmanager/deploy/parts.matescb.cz-le-ssl.conf \
   /etc/apache2/sites-available/parts.matescb.cz-le-ssl.conf
apache2ctl configtest && systemctl reload apache2
```

**After a certbot re-issue:** `certbot renew` only rotates the cert files
(`SSLCertificateFile` / `SSLCertificateKeyFile`) — it does **not** rewrite
the `ProxyPass` block. However, if you ever run `certbot --apache` again
from scratch, it regenerates the ssl conf and overwrites any manual edits.
Re-copy the canonical file from the repo immediately afterwards.

### Drain mode for destructive migrations

Use this procedure when a migration is expected to take more than a few
seconds (e.g. table rewrites, large backfills) so users see a clean
"maintenance" page instead of 500/503 errors.

**Enter drain mode**

```bash
# 1. Copy the maintenance assets onto the host.
sudo cp /srv/stockmanager/deploy/maintenance.html /var/www/html/maintenance.html
sudo cp /srv/stockmanager/deploy/parts.matescb.cz.maintenance.conf \
        /etc/apache2/conf-available/parts-maintenance.conf

# 2. Enable the drop-in (serves 503 + maintenance page for all non-health requests).
sudo a2enconf parts-maintenance
sudo apache2ctl configtest && sudo systemctl reload apache2

# 3. Verify: browsing the site shows the maintenance page;
#    /api/health still returns 200.
curl -s https://parts.matescb.cz/api/health
# 200 → {"data":{"status":"ok","db":"ok","uploads":"ok"},...}
# 503 → structured body; see ## Health endpoint below
```

**Take a pre-migration snapshot**

```bash
/srv/stockmanager/deploy/backup.sh
```

**Run the migration**

```bash
# In the currently-running backend container (before the new image is built).
cd /srv/stockmanager
sudo -u deploy docker compose -f docker-compose.prod.yml --env-file .env.prod \
    exec backend alembic upgrade head
```

**Deploy the new image**

```bash
cd /srv/stockmanager
sudo -u deploy git fetch --quiet origin main
sudo -u deploy git reset --hard origin/main
sudo -u deploy docker compose -f docker-compose.prod.yml --env-file .env.prod \
    up -d --build
```

**Exit drain mode**

```bash
sudo a2disconf parts-maintenance
sudo apache2ctl configtest && sudo systemctl reload apache2
```

**Verify**

```bash
curl -s https://parts.matescb.cz/api/health
# 200 → {"data":{"status":"ok","db":"ok","uploads":"ok"},...}
# 503 → structured body; see ## Health endpoint below
```

### If you ever move TLS into the docker stack

Today certbot's Debian package reloads Apache automatically after renewal
(via `/etc/letsencrypt/renewal-hooks/deploy/apache`).  If TLS ever
terminates inside the docker stack instead (nginx in the `web` container
holds the cert), that hook no longer reloads the right thing and the
container would serve the expired cert until the next `docker compose up`.

- **Apache reload-on-renewal goes away** because there is no Apache in
  that scenario; the certbot package hook becomes a no-op.
- **Install the dormant hook** at
  `deploy/letsencrypt-deploy-hook.sh.example` as
  `/etc/letsencrypt/renewal-hooks/deploy/stockmanager-reload.sh`
  (executable, owned by root).  The script runs
  `docker compose … exec web nginx -s reload` so nginx picks up the fresh
  cert without a full container restart.
- **Validate** with
  `certbot renew --dry-run --deploy-hook /etc/letsencrypt/renewal-hooks/deploy/stockmanager-reload.sh`.

**BOM / scan-import timeouts (INFRA2-019).** Both proxy layers must agree:
the in-container nginx sets `proxy_read_timeout 5m` / `proxy_send_timeout 5m`
for `POST /api/projects/*/bom/import` and `POST /api/parts/bulk-import-from-scan`
(see `deploy/nginx-web.conf`), and **both** Apache vhosts (`:80` and `:443`)
set `timeout=300` on their `ProxyPass` directives (see
`deploy/parts.matescb.cz.conf` and `deploy/parts.matescb.cz-le-ssl.conf`).
Production HTTPS traffic terminates on the `:443` vhost, so the SSL file is
the load-bearing one for live BOM/scan-import calls; the `:80` vhost mainly
serves the HTTP→HTTPS redirect plus `/.well-known` for cert renewal. If you
change one, keep the other in sync. **The Apache vhost change is not
auto-deployed** — after merging, run the `cp` + `systemctl reload apache2`
commands above on the VPS for **both** files.

## Backups

Two volumes need covering:

- `db_data` — postgres. `pg_dump` is sufficient for a single-host setup.
- `uploads` — lot photos / datasheets. `pg_dump` does not cover this.

Backups run via the project-agnostic **vps-backup** service at
[matescb/vps-backup](https://github.com/matescb/vps-backup), cloned to
`/srv/backup/` on the VPS. stockmanager is a profile
(`profiles/stockmanager.conf`) — the runner does pg_dump, age-encrypt,
push to NAS, and GFS-prune for every project on the box.

**Pipeline**: `pg_dump | gzip | age -r $RECIPIENT` for the DB,
`tar czf - <volume> | age -r $RECIPIENT` for uploads. Each artifact is
verified (size floor + age header check), copied into a VPSfree NAS
dataset mounted at `/mnt/nas-backups/`, then promoted (hardlinked) into
`weekly/` on Sundays and `monthly/` on the 1st. GFS retention prunes
to 14 daily / 8 weekly / 6 monthly.

**Cron** (in `/etc/cron.d/vps-backup`):

```cron
30 3 * * * root /srv/backup/bin/run-backup.sh stockmanager >> /var/log/vps-backup.log 2>&1
```

**Layout on disk**:

```
/srv/backups/stockmanager/                              # local, 7-day retention
    db-2026-05-02.sql.gz.age                            # nightly
    assets-2026-05-02.tar.gz.age                        # nightly
    pre-deploy-2026-05-03T1420-abc1234.sql.gz.age       # pre-deploy (deploy/predeploy-dump.sh)
/mnt/nas-backups/stockmanager/                          # NAS, GFS retention
    daily/db-2026-05-02.sql.gz.age
    weekly/db-2026-05-03.sql.gz.age                     # Sundays
    monthly/db-2026-06-01.sql.gz.age                    # 1st of month
```

Pre-deploy dumps are written by [`deploy/predeploy-dump.sh`](../deploy/predeploy-dump.sh)
from the SSH deploy step (after `git reset --hard origin/main`, before
`docker compose up --build`). They use the same `pg_dump | gzip | age -r $RECIPIENT`
pipeline as the nightlies — i.e., **no unencrypted SQL ever touches the VPS disk**
(closes #287). The script refuses to run if `BACKUP_AGE_RECIPIENT` is unset or still
the `age1...` placeholder. Retention is the last 14 pre-deploy dumps, separate from
the nightly schedule.

If you are upgrading past #287 and have legacy `pre-deploy-*.sql.gz` (no `.age`
suffix) files on the VPS, the new retention loop will not delete them. After the
first encrypted deploy lands cleanly, remove them by hand:

```bash
ls /srv/backups/stockmanager/pre-deploy-*.sql.gz   # confirm what's there
rm /srv/backups/stockmanager/pre-deploy-*.sql.gz   # one-shot cleanup
```

The local copy exists for fast restores and verification; the NAS copy is
the durable one. If the VPS is destroyed, the encrypted NAS dataset is the
recovery surface (closes INFRA2-003).

The legacy script at [`deploy/backup.sh`](../deploy/backup.sh) is kept in
the repo for one cycle as a fallback; it will be removed once the new
service has run cleanly for a week.

Run a backup manually any time before a risky operation:

```bash
/srv/backup/bin/run-backup.sh stockmanager
```

Non-zero exit pings `BACKUP_HEALTHCHECK_FAIL_URL` (see below) and surfaces
in `/var/log/vps-backup.log`.

### Dead-man's-switch alerting (INFRA-006)

Cron mail is unreliable because it requires a working MTA and is often
silently lost. `backup.sh` now supports explicit ping-on-success /
ping-on-failure via two optional env vars in `.env.prod`:

| Variable | Purpose |
|---|---|
| `BACKUP_HEALTHCHECK_OK_URL` | Pinged at the end of a successful run |
| `BACKUP_HEALTHCHECK_FAIL_URL` | Pinged immediately via `trap ERR` on any non-zero exit |

Recommended service: [healthchecks.io](https://healthchecks.io) (free tier is
sufficient). Create one check, copy its ping URL into `BACKUP_HEALTHCHECK_OK_URL`,
and copy the `/fail` endpoint URL into `BACKUP_HEALTHCHECK_FAIL_URL`. This gives
two alert modes:

- **Missed-ping alert** — the check goes "Late" if the backup didn't run at all
  (cron failed, host was down, etc.).
- **Explicit failure alert** — immediate notification when the script itself errors.

Both vars default to empty; leaving them unset preserves the previous cron-mail-only
behaviour.

### Recipient key + private-key escrow

**Operator action required before first backup run:**

1. **Install `age` on the VPS** (small static binary, no runtime deps):

   ```bash
   curl -Lo /usr/local/bin/age \
       https://github.com/FiloSottile/age/releases/latest/download/age-linux-amd64
   curl -Lo /usr/local/bin/age-keygen \
       https://github.com/FiloSottile/age/releases/latest/download/age-linux-amd64
   chmod +x /usr/local/bin/age /usr/local/bin/age-keygen
   ```

   Adjust the release URL to the latest version from
   <https://github.com/FiloSottile/age/releases>.

2. **Generate a keypair on a secure, off-VPS machine:**

   ```bash
   age-keygen -o backup-key.txt
   # Public key: age1xxxx...
   ```

   The file `backup-key.txt` contains both the private key (secret) and
   the public key (safe to share).

3. **Add the public key to `.env.prod` on the VPS:**

   ```bash
   sudo -u deploy $EDITOR /srv/stockmanager/.env.prod
   # Set BACKUP_AGE_RECIPIENT=age1xxxx...  (the public key printed above)
   ```

4. **Escrow the private key off-VPS.** Store `backup-key.txt` in a secure
   location — a password manager, encrypted offline storage, or a secrets
   manager. The VPS holds only the public key; restoring backups requires
   the private key to be brought in manually.

5. **Verify the first nightly backup** by checking
   `/var/log/stockmanager-backup.log` the morning after, or run the script
   manually:

   ```bash
   /srv/stockmanager/deploy/backup.sh
   ```

### Restore (encrypted backups)

The vps-backup service ships an interactive restore script that walks the
NAS hierarchy (`daily/` → `weekly/` → `monthly/` fallback), prompts for
the off-VPS identity key, integrity-checks the artifact, and refuses to
overwrite anything without `--confirm-destructive`.

Copy your private key onto the VPS for the restore window only (e.g. via
`scp backup-key.txt v:/tmp/`), then:

```bash
# Always dry-run first — checks decrypt + gunzip integrity, then aborts:
/srv/backup/bin/restore.sh stockmanager 2026-05-02 db
# (prompts for the path to the identity file)

# Real DB restore:
/srv/backup/bin/restore.sh stockmanager 2026-05-02 db --confirm-destructive

# Same shape for the assets volume:
/srv/backup/bin/restore.sh stockmanager 2026-05-02 assets --confirm-destructive
```

After the restore window, scrub the key from the VPS:

```bash
shred -u /tmp/backup-key.txt
```

If the artifact you need is older than `RETAIN_NAS_DAILY` (14 days), the
restore script will pull it from the `weekly/` or `monthly/` tier
automatically — same command, same date argument.

For point-in-time recovery look at `pgBackRest` or `barman` — vps-backup
is daily-granular only and does not stream WAL.

## Monitoring

**Operator action required — this cannot be automated through CI.**

Configure an external uptime check on [UptimeRobot](https://uptimerobot.com)
(free tier, 5-minute interval):

| Setting         | Value                                                         |
|-----------------|---------------------------------------------------------------|
| Monitor type    | HTTPS                                                         |
| URL             | `https://parts.matescb.cz/api/health`                        |
| Method          | GET                                                           |
| Expected status | 200                                                           |
| Keyword match   | `"status":"ok"` (present in response body)                    |
| Interval        | 5 minutes                                                     |
| TLS expiry      | Enable if the plan includes it (catches cert renewal failure) |

**What this catches:** host-down, TLS-broken, Apache-crashed,
container-crashed, DB unreachable, and uploads volume not writable (any of
these causes `/api/health` to return 503). See [Health endpoint](#health-endpoint)
for the full response shapes.

**Credentials:** store the UptimeRobot login in the same secrets escrow
as other SaaS credentials (see #95 — secret rotation runbook). Do not put
them in `.env.prod` or the repo.

**Planned maintenance:** pause the monitor from the UptimeRobot dashboard
before triggering a deploy that causes a longer-than-usual restart (e.g.
a heavy migration). Resume it once `curl -fsS https://parts.matescb.cz/api/health`
returns 200 (200 body: `{"data":{"status":"ok","db":"ok","uploads":"ok"},...}`; 503
returns a structured body — see [Health endpoint](#health-endpoint)).

## Health endpoint

`GET /api/health` is the single liveness + readiness probe for the stack.
It runs two checks synchronously:

1. **Database**: executes `SELECT 1` via the SQLAlchemy engine. Any exception
   (connection refused, auth failure, timeout) marks the check failed and
   surfaces the Python exception class name in the response.
2. **Uploads volume**: calls `os.access(UPLOAD_DIR, os.W_OK)` to confirm the
   volume is mounted and the process can write to it.

Both checks must pass for a 200 response.

### 200 — healthy

```json
{
  "data": { "status": "ok", "db": "ok", "uploads": "ok" },
  "status": { "category": "ok", "message": "OK" }
}
```

### 503 — unhealthy

The `detail` dict is spread by `core/responses.py::http_exception_handler`
onto the standard `{data: null, status: {...}}` envelope. Example where the
DB is unreachable:

```json
{
  "data": null,
  "status": {
    "category": "server_error",
    "message": "service unhealthy"
  },
  "db": "error: OperationalError",
  "uploads": "ok"
}
```

Example where the uploads volume is missing or read-only (DB is fine):

```json
{
  "data": null,
  "status": {
    "category": "server_error",
    "message": "service unhealthy"
  },
  "db": "ok",
  "uploads": "not writable: /data/uploads"
}
```

The `db` field is either `"ok"` or `"error: <ExceptionClassName>"`.
The `uploads` field is either `"ok"` or `"not writable: <path>"`.

### Callers

| Caller | Notes |
|--------|-------|
| `docker-compose.prod.yml` healthcheck | Controls when the `web` container starts; determines `docker compose ps` status for the `backend` service. |
| Post-deploy CI gate | `curl /api/health` retried in the deploy script so a failed migration, missing env var, or DB outage fails the deploy job rather than returning a green CI result on a broken prod. |
| UptimeRobot external monitor | 5-minute interval; see [Monitoring](#monitoring). |
| Manual smoke | Run `curl -fsS https://parts.matescb.cz/api/health` after any operator-driven change to confirm the stack is healthy. |

## Base image pinning (INFRA2-015)

All three Docker base images are pinned by digest, not tag, so a compromised
or republished `node:20-alpine` / `nginx:alpine` / `python:3.12-slim` tag can
never silently change what we build:

| File | Stage | Image |
|------|-------|-------|
| `backend/Dockerfile` | builder | `python:3.12@sha256:…` |
| `backend/Dockerfile` | runtime | `python:3.12-slim@sha256:…` |
| `web/Dockerfile.prod` | build | `node:20-alpine@sha256:…` |
| `web/Dockerfile.prod` | runtime | `nginx:alpine@sha256:…` |

### Bumping a digest

Resolve the current manifest-list digest (multi-arch index):

```bash
curl -s "https://registry.hub.docker.com/v2/repositories/library/<image>/tags/<tag>" \
    | python3 -c "import sys,json; print(json.load(sys.stdin)['digest'])"
```

Then update the `@sha256:` line in the Dockerfile and the `# Digest pinned on`
comment. Open as a normal PR — CI's `backend-tests` and `web-build` jobs will
exercise the new image.

### Dependabot

`.github/dependabot.yml` configures weekly Dependabot PRs for the `docker`
ecosystem targeting `backend/` and `web/` directories. Dependabot will open
PRs automatically when newer digests are available. Review and merge them like
any dependency-bump PR; CI gates protect against regressions.

### Buildkit cache hygiene

The VPS build cache accumulates layers from previous builds. If you need to
evict stale layers (e.g. after a security incident or after rotating secrets
from build args), run on the VPS:

```bash
docker buildx prune -af
```

This forces a full cold rebuild on the next deploy. After INFRA2-015 landed,
sourcemaps are no longer emitted during VPS builds (only in CI where
`SENTRY_AUTH_TOKEN` is set), so the build cache no longer accumulates `.map`
files.

## Header hardening (SEC2-018)

Two surfaces were tightened to avoid advertising the stack identity:

**nginx `Server` header suppression.** uvicorn sets `Server: uvicorn` on every
response. `deploy/nginx-web.conf` now suppresses this with:

- `server_tokens off;` — prevents nginx from emitting its own version string
  in the `Server` header and in default error pages.
- `proxy_hide_header Server;` inside the `/api/` proxy block — drops the
  upstream `Server: uvicorn` header before the response reaches the client.

These directives are in the in-container nginx config that the `web` container
runs (`web/Dockerfile.prod` copies it to `/etc/nginx/conf.d/default.conf`).
They take effect on the next `docker compose up --build`.

**CI traceback-leak guard.** `backend/scripts/check_no_traceback_leaks.py`
walks `backend/app/` via the Python AST and fails if any
`HTTPException(detail=…)` argument contains traceback-related identifiers
(`traceback`, `format_exc`, `format_exception`, `exc_info`, `__class__`).
The check runs as a fast step in `.github/workflows/ci.yml` before pytest,
preventing accidental stack-trace exposure in error responses from ever
reaching `main`. The corresponding tests live in
`backend/tests/test_no_traceback_leaks.py`.
