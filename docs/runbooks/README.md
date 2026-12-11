# Runbooks

Audience: engineer / on-call

How to handle ops scenarios. Each runbook follows the template in [STYLE.md](../STYLE.md#runbook-pages-docsrunbooksscenariomd): When · Severity · TTR · Pre-flight · Steps · Verify · Rollback · Post-mortem.

## Severity matrix

| Severity | Definition | Example | Response time |
|---|---|---|---|
| **SEV-1** | Production down or data loss in progress | DB unreachable, prod 5xx rate > 5%, backup chain broken | < 15 min |
| **SEV-2** | Partial outage; users can work around | One feature broken (e.g. provider lookup), slow responses | < 1 hour |
| **SEV-3** | Degradation, not outage | Sentry noise spike, single workspace issue | < 1 day |
| Routine | Scheduled maintenance | Secret rotation, backup verification | per cadence |

## Index

| Runbook | Severity (typical) | Subject |
|---|---|---|
| [secret-rotation](secret-rotation.md) | Routine | Rotate `SESSION_SECRET`, `POSTGRES_PASSWORD`, `WORKSPACE_SECRETS_KEY`, Sentry tokens, deploy SSH key, age recipient |
| [backup-restore](backup-restore.md) | Routine / SEV-1 | Verify backups, manually trigger, restore from a daily/weekly/monthly snapshot |
| [prod-rollback](prod-rollback.md) | SEV-1 | Roll back a bad deploy via revert-and-redeploy or emergency `git reset --hard` on the VPS |
| [migration-recovery](migration-recovery.md) | SEV-1 | Recover from a failed alembic migration; drain mode, point-in-time restore |
| [maintenance-mode](maintenance-mode.md) | Routine / SEV-1 | Toggle Apache maintenance mode and verify the backend outage fallback |
| [sentry-triage](sentry-triage.md) | SEV-2/3 | Issue → release → sourcemap workflow for resolving production exceptions |
| [on-call-quickstart](on-call-quickstart.md) | n/a | Alerts, dashboards, escalation, what to do in the first 5 minutes of a page |
| [incident-response](incident-response.md) | SEV-1/2 | Severity triage, comms cadence, post-mortem template |
| [smtp-outage](smtp-outage.md) | SEV-2 | Signup verification + invitation emails fail; degraded paths |
| [provider-outage](provider-outage.md) | SEV-2 | DigiKey or Mouser API unavailable; user-visible impact and mitigation |
| [scan-import-retry](scan-import-retry.md) | SEV-3 | Retry scan-import safely without bypassing idempotency |
| [workspace-recovery](workspace-recovery.md) | SEV-2 | Restore a disabled workspace, audit a suspected isolation leak |
| [analytics-umami](analytics-umami.md) | Routine / SEV-3 | Self-hosted Umami: rotate website ID, disable tracking, debug a missing pageview |
| [spec-normalize](spec-normalize.md) | Routine | One-off backfill: re-key legacy provider specs onto the canonical schema, dry-run → review CSV → `pg_dump` → `--apply` |
| [provider-refresh](provider-refresh.md) | Routine | Re-ask every provider a part is linked to and write back what they answer now; throttled, quota-aware (exit 3), dry-run → review CSV → `pg_dump` → `--apply` |
| [label-printer](label-printer.md) | Routine / SEV-3 | Printer bring-up, switching the loaded roll, jobs stuck in `queued` or ending `failed` |
| [unit-secrets-server](unit-secrets-server.md) | Routine / SEV-3 | Unit secrets on the server: what is stored, what a database leak exposes, archiving a lost YubiKey's recipient, who fetched a key |
| [unit-secrets](unit-secrets.md) | Routine / SEV-3 | Store, retrieve and re-encrypt (`rewrap`) age-encrypted unit MCU keys with `sm-unit`; add, replace or lose a YubiKey |
| [parametric-cad-rollout](parametric-cad-rollout.md) | Routine | Move a workspace onto parametric CAD: category-seed → cad-wire → category-refine → spec-normalize → symbol-collapse → footprint-collapse → footprint-dedupe → part-rename --strip-role, each dry-run → CSV to owner → `pg_dump` → `--apply`, with per-step rollback |

## Where dashboards live

- **Sentry**: <project URL — TODO(verify): fill from `SENTRY_PROJECT` env in deploy job>
- **Umami**: `https://stats.matescb.cz` (self-hosted, separate VPS service)
- **UptimeRobot**: <monitor URL — TODO(verify)>
- **GitHub Actions**: https://github.com/<org>/stockManager/actions
- **VPS** (SSH): `ssh deploy@<vps-host>` — host in `docs/deployment.md`
- **Healthchecks.io** (backup heartbeat): <project URL — TODO(verify): from `BACKUP_HEALTHCHECK_OK_URL`>
