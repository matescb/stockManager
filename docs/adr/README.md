# Architecture Decision Records

Audience: engineer

Each ADR captures one decision: why it was made, what it forbids, what the alternatives were. The first 17 are retro-documented from the rules in `CLAUDE.md` ("Hard invariants" + "Things that have bitten us"). They are dated 2026-05-03 with status **Accepted (retro-documented from existing code)**.

New ADRs follow the template in [STYLE.md](../STYLE.md#adr-pages-docsadrnnnn-slugmd).

## Index

| # | Title |
|---|---|
| 0001 | [Append-only stock ledger](0001-append-only-stock-ledger.md) |
| 0002 | [Code-enforced workspace isolation](0002-code-enforced-workspace-isolation.md) |
| 0003 | [API envelope: `{ data, status }`](0003-api-envelope-data-status.md) |
| 0004 | [MPN uniqueness per workspace](0004-mpn-uniqueness-per-workspace.md) |
| 0005 | [Content-addressed asset storage](0005-content-addressed-assets.md) |
| 0006 | [Bag-signature normalization for scan idempotency](0006-bag-signature-normalization.md) |
| 0007 | [Provider catalog vs spec key split](0007-provider-catalog-vs-spec-split.md) |
| 0008 | [No `verify=False` on httpx clients](0008-no-tls-verify-false.md) |
| 0009 | [`docker-compose.prod.yml` `command:` is JSON-array form](0009-compose-prod-command-array-form.md) |
| 0010 | [`backend-init` one-shot service chowns `/data`](0010-backend-init-chown-one-shot.md) |
| 0011 | [Session cookie `secure` gated on `APP_ENV == "prod"`](0011-secure-cookie-env-gated.md) |
| 0012 | [uvicorn `--workers 1` for slowapi correctness](0012-uvicorn-single-worker-slowapi.md) |
| 0013 | [`--timeout-graceful-shutdown` < `stop_grace_period`](0013-graceful-shutdown-vs-stop-grace.md) |
| 0014 | [Sentry auth token must not enter Docker build context](0014-sentry-token-out-of-build-context.md) |
| 0015 | [Base images digest-pinned, Dependabot-rotated](0015-digest-pinned-base-images.md) |
| 0016 | [Sourcemaps emitted in CI only](0016-sourcemaps-ci-only.md) |
| 0017 | [Step-of-N PRs use `Refs #N`, not `Closes #N`](0017-step-of-n-prs-refs-not-closes.md) |
| 0018 | [Prod email verification requires SMTP; never log verification tokens](0018-prod-smtp-fail-closed.md) |
| 0019 | [Self-hosted Umami for product analytics, env-gated tracker](0019-umami-self-hosted-analytics.md) |
| 0020 | [TrustedParts sourcing provider split](0020-trustedparts-sourcing-provider-split.md) |
| 0021 | [Periodic jobs run in a backend-cron sidecar](0021-periodic-jobs-scheduler.md) |
| 0022 | [TrustedParts schema version pinning](0022-trustedparts-schema-version-pinning.md) |
| 0023 | [Outbound provider backoff](0023-outbound-provider-backoff.md) |
| 0024 | [`/api/auth/verify` is CSRF-exempt](0024-auth-verify-csrf-exemption.md) |
| 0025 | [Universal `audit_log` coverage for workspace mutations](0025-universal-audit-log-policy.md) |
| 0026 | [Sentry traces are explicitly sampled; Replay is opt-in](0026-sentry-sampling-and-replay.md) |
| 0027 | [Preserve ledger history on part delete](0027-ledger-history-on-part-delete.md) |
| 0028 | [Hard-delete policy and workspace trigger contract](0028-hard-delete-policy-and-workspace-trigger-contract.md) |
| 0029 | [API tokens, and the CSRF exemption for `Authorization`-bearing requests](0029-api-tokens-and-csrf-exemption.md) |
| 0030 | [The MCP server is an in-process, stateless mount over the service layer](0030-mcp-server-surface.md) |
| 0031 | [A workspace has one primary parts provider and any number of secondaries, each in its own field namespace](0031-primary-and-secondary-parts-providers.md) |
| 0032 | [2D symbol/footprint previews render server-side with kicad-cli, not in-browser](0032-server-side-kicad-cli-2d-rendering.md) |
| 0033 | [Datasheet fetches drop the host allow-list and pin the resolved IP instead](0033-datasheet-fetch-drops-host-allow-list.md) |
| 0034 | [Per-category canonical spec schema for provider specs](0034-spec-schema.md) |
| 0035 | [The workspace, not the client, defines which fields a part must have](0035-workspace-part-policy.md) |
| 0036 | [Part documents extend the datasheet fetch policy to a cron-only `document` kind](0036-part-documents-cron-only-any-host.md) |
| 0037 | [A part's symbol and footprint inherit from its category tree, per class](0037-category-cad-defaults-resolution.md) |
| 0038 | [JLCPCB is a code-keyed secondary provider, and only its component reads can be reached](0038-code-keyed-provider-jlcpcb.md) |
