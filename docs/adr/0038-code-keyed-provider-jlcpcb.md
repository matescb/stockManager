# ADR-0038: JLCPCB is a code-keyed secondary provider, and only its component reads can be reached

Audience: engineer

- **Status**: Accepted
- **Date**: 2026-12-27
- **Supersedes**: —
- **Superseded by**: —

## Context

The owner wants live JLCPCB assembly stock and price per part and per BOM
(edaflow SM-022). Price and stock are per-distributor data, which is what the
secondary tier of [ADR-0031](0031-primary-and-secondary-parts-providers.md)
exists for. Two things about JLC's open API do not fit that ADR's
five-edit recipe.

1. **No search by MPN.** JLC's component API answers only for its own
   catalogue numbers (`C1525`). Every flow built so far discovers a provider
   by MPN:
   - `catalog_lookup`, and through it link-on-create, which refuses a part
     no provider sells;
   - the sweep's `--link-missing-providers` and `--include-unlinked` passes;
   - `refresh_part` itself.

   Asking JLC by MPN gets "could not search". Read as "does not sell it",
   that would refuse real parts at create time.
2. **The same credentials can order and pay.** JLC's API also creates PCB
   orders (`/overseas/openapi/pcb/…`) and reads the payment account. A
   stock-and-price integration must never be one bug away from those.

A third difference is mechanical: JLC signs with three values (App ID,
access key, secret key), and `workspace_provider_credentials` had two
columns.

## Decision

**A provider can be code-keyed.** `provider_fields.CODE_KEYED_PROVIDER_NAMES`
lists the providers that know parts only by their own number, and
`searches_by_mpn()` is the one predicate.

- Every MPN-driven flow skips a code-keyed provider: `catalog_lookup`
  (`configured_clients`), and with it link-on-create, plus the sweep's
  `provider_order` for both flags.
- `refresh_part` asks a code-keyed provider with
  `part_provider_links.external_id`, or with `external_id` passed by the
  caller, which is how a person links a part. With neither it raises
  `MissingCodeError` (400) and calls nothing.
- The answer is not held against the part's MPN. The person who chose the
  number made that call, and the planned matching job checks MPN plus
  manufacturer before it proposes one.
- A code-keyed provider is never a primary. `WorkspacePatch.parts_provider`
  does not list it, because the primary is the tier asked by MPN.

**One path allow-list, enforced before signing.**
`providers/jlcpcb.py::_ALLOWED_PATHS` holds the two component reads.
`_signed_post` refuses any other path before a signature exists. The set is
pinned by `tests/test_jlcpcb_provider.py`, so reaching an order or payment
endpoint takes an edit to that set and to its test.

**A third credential column.** Alembic 0099 adds nullable
`api_extra_encrypted`. JLCPCB maps App ID → `api_key`, access key →
`api_secret`, secret key → `api_extra`. The PUT route refuses `api_extra`
for any other provider.

**Catalog data only.** JLC writes `jlcpcb:`-namespaced catalog keys:
`JLC P/N`, `Assembly stock (qty)`, `Library type`, `Minimum order (qty)`,
`Attrition (qty)`, and `Unit price (N+)` in USD.
- It writes no canonical spec, so it stays out of `PROVIDER_PRECEDENCE`.
- It writes no part column, not even a NULL `category_id`. JLC's taxonomy is
  not one we want filing parts.
- Its stock key is distinct from `In stock (qty)` on purpose. It is JLC's
  assembly stock, not LCSC's and not the owner's.

## Consequences

- **Adding another code-keyed provider** means the ADR-0031 recipe plus one
  name in `CODE_KEYED_PROVIDER_NAMES`. Its number format belongs to its own
  module; `provider_refresh._query_for` currently normalises JLC
  C-numbers, and a second provider would make that a per-provider hook.
- **No bulk discovery yet.** A part has no JLC data until it is linked, by
  hand or by the planned `jlc-match` operator job. That job uses the public
  MPN→C-number mirror; the mirror omits parts with fewer than 5 in stock,
  so a miss there is never "JLC does not have it".
- **Signed requests are never replayed.** The JLC client signs each attempt
  afresh and does not use the shared retrying transport. A failed call is
  one breaker failure, and the next refresh tries again.
- JLC's rate limits are undocumented. A 429 reads as quota, so the sweep
  stops. Nothing refreshes JLC on a schedule.

## See also

- [ADR-0031](0031-primary-and-secondary-parts-providers.md): the two tiers.
- [docs/domain/providers.md](../domain/providers.md#jlcpcb): the client.
