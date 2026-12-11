# ADR-0038: Units — individually tracked items, an event log as truth, and one stock rule

Audience: engineer

- **Status**: Accepted
- **Date**: 2026-12-11
- **Supersedes**: —
- **Superseded by**: —

## Context

Stock is counted, not individual: the ledger (ADR-0001) knows "5 boards in
lot X on shelf A", never "board 7K2M9QX4 was flashed with 1.2.0, went into
device 3, and is at the customer's pumping station". The owner needs the
second for assembled and bare boards (from JLCPCB, bare, assembled, or
assembled then hand-finished; and from in-house builds), finished devices,
modems and SIM cards: their state, firmware, modifications, whereabouts,
what is inside what, and an as-built configuration list (ABCL) per device.

Owner decisions that constrain the model:

- A device CONTAINS individually tracked items, and items are swapped
  between devices.
- Serials are minted by stockManager: the code on a pre-printed 10x5 mm
  label. The MCU unique id is an extra identifier, not the serial.
- Whereabouts are the owner's storage locations AND customers/sites.
- Firmware and state are written both by flashing/test scripts over the
  API and by hand.
- MCU keys are stored only as age ciphertext to two or more YubiKey
  recipients; the server holds no key and never decrypts (secrets table:
  a follow-up builder, same ADR).

## Decision

1. **Tables** (alembic 0099, all workspace-owned, trigger contract of
   ADR-0028): `places` (customer / site / repair / other, a site may sit
   under a customer), `units`, `unit_identifiers` (unique per workspace,
   kind, value), `unit_events`.
2. **The event log is the truth; the unit columns are a cache.**
   `units.state`, `fw_version`, `fw_image_sha256`, `storage_location_id`,
   `place_id` and `parent_unit_id` are written by exactly one function,
   `backend/app/domain/units/service.py::record_event`, in the same
   transaction as the event. It folds the event with the pure
   `apply_event`; `replay` folds the whole log with the same function.
   Replay order is `unit_events.seq` (recording order), not `occurred_at`,
   which a script may backdate.
3. **`unit_events` is append-only.** A BEFORE UPDATE OR DELETE trigger
   refuses every UPDATE and every DELETE except the ON DELETE CASCADE from
   the unit or the workspace and the ON DELETE SET NULL of an actor user,
   api token or stock entry (only those columns, only to NULL, only from
   the RI action) (`alembic/versions/0099_units_core.py`,
   `unit_events_append_only`). `unit_secrets` and `unit_abcl_snapshots`
   let their `created_by` SET NULL through the same way, so a user who
   recorded history can still be deleted. An `idempotency_key`, unique per workspace,
   lets a station retry a post safely: a repeat returns the first event
   and writes nothing.
4. **Whereabouts.** At most one of `storage_location_id` and `place_id`
   (CHECK `ck_units_one_location`); a unit with a parent carries neither
   (CHECK `ck_units_contained_has_no_location`) and is where its parent
   is. Effective whereabouts walk the parent chain to the root. No self
   containment (CHECK) and no cycles (checked in the service before an
   install).
5. **A unit's serial is its object code.** `object_codes.entity_type` and
   `label_templates.entity_type` gain `'unit'` (alembic 0100). Creating a
   unit ASSIGNS the pre-printed label's code — a blank code minted for this
   workspace (`POST /api/codes/blank`, alembic 0097) — or mints one when no
   code is given. A code that is not an unassigned blank of this workspace
   is refused (`unit.code_unknown` 422, `unit.code_taken` 409).
6. **Stock rule — one source of truth.** Boards arrive as a LOT counted by
   the ledger (order receive or build output). Individualising a board
   creates a unit with `source_lot_id` and writes NO ledger row while the
   unit is in the owner's stock. A unit is in the owner's stock when it
   has no parent, no place, and is not `scrapped`. On the transition out
   of stock exactly one ledger row of -1 (`unit_out`) is written against
   the lot; on the transition back one row of +1 (`unit_return`). Both are
   built only in `backend/app/domain/stock/service.py`
   (`unit_leaves_stock`, `unit_returns_to_stock`). A unit with no source
   lot (a SIM typed in by hand) never touches the ledger. Moving a unit
   between storage locations writes no ledger row.
7. **ABCL is a read; its snapshots are frozen.** The as-built
   configuration list is built from the cache, identifiers and the log
   (`backend/app/domain/units/abcl.py`), never stored as a second truth.
   `unit_abcl_snapshots` (alembic 0102) holds frozen copies, versioned
   1..n per unit and immutable by trigger (UPDATE refused, DELETE only by
   cascade). A snapshot is taken explicitly; a move to a `customer` or
   `site` place only suggests one. Secrets appear in an ABCL as a count.

8. **Stations get a narrowly scoped token** (alembic 0103). `api_tokens.scope`
   is `full` (every existing token, unchanged), `station`, or `secrets`
   (the `sm-unit` secret routes and nothing else; the only token scope
   the ciphertext and secret-write routes accept). A station token
   may only read a unit by code and post bench events / a test report on it
   (`core/deps.py::station_route_allowed`, enforced in `resolve_live_token`
   so header, URL-path and MCP credentials all pass it); MCP refuses it.
   Bench events (`fw_flashed`, `test_result`, `state_changed`,
   `identifier_added`, `note`) go through one function,
   `domain/units/station.py::record_bench_event`, used by the REST route
   and the MCP `record_unit_event` tool alike: `idempotency_key` required,
   `occurred_at` within 7 days back / 5 minutes ahead. A `fw_flashed` with
   `result: fail` is recorded but does not change the cached firmware. No
   unit secret is reachable through MCP.

9. **Intake cap.** Labelling a lot (`POST /api/lots/{lot_id}/units`,
   `backend/app/domain/units/intake.py`) creates units and writes no
   ledger row. A lot yields at most its on-hand quantity minus its units
   still in the owner's stock (`service.require_lot_capacity`, under the
   per-part stock lock); `create_unit` applies the same cap to any unit
   created in stock from a lot. Scanned codes bind through
   `service.assign_code_to_unit`, which assigns the blank sticker's
   `object_codes` row through `codes.service.assign` — the one place a
   blank code gets an owner.

## Consequences

- **Good**: lot quantity + lot-sourced units outside stock is invariant
  (`backend/tests/test_units.py::test_stock_rule_total_plus_outside_is_invariant`),
  so stock reports stay correct without knowing units exist.
- **Good**: history is complete by construction; the ABCL is a read over
  events and containment, not a second store.
- **Trade-offs**: the -1 row picks the unit's bin when the lot has stock
  there, else the lot's fullest bin — the unit's bin and the lot's bin
  may disagree because unit moves inside storage do not touch the ledger.
- **Trade-offs**: hard-deleting a referenced row SETs NULL on the unit
  (ADR-0028); the cache then differs from a replay of the log for that
  column. Nothing in the app hard-deletes a storage location, place or
  unit that is referenced.
- **What it forbids**: writing a cached unit column anywhere except
  `record_event`; inserting a `StockEntry` from units code; UPDATE or
  DELETE of `unit_events`; a unit with both a storage location and a
  place; keys or plaintext secrets in `unit_events.payload` or
  `audit_log.comment`.

## Secrets addendum (alembic 0101)

- **Stored, never read.** `unit_secrets.ciphertext` is an ASCII-armoured
  age file the client (`sm-unit`) encrypted to two or more YubiKey
  recipients. The server checks shape (armour lines, base64 body, ASCII,
  ≤ 64 KiB) and bookkeeping (≥ 2 distinct active recipients of the
  workspace), holds no key material and has no decrypt path.
- **Supersede, keep.** A new secret for the same `(unit, kind, label)`
  sets `superseded_at` / `superseded_by_id` on the old row; nothing is
  deleted. A rewrap after a key loss is just a new version.
- **One exit.** Ciphertext leaves through
  `GET …/secrets/{sid}/ciphertext` only — owner/admin, one
  `unit_secret.fetched` audit row per fetch, no unit event for a read.
  Adding writes a `secret_added` event with `{kind, label}` only. The
  Sentry scrubber cuts any armoured age block from messages, exceptions
  and breadcrumbs (`backend/app/main.py:67`).
- **Why owner/admin for fetch, member+ for add.** A bench may provision
  keys as a member; reading the encrypted key back is the owner's job
  (they hold the YubiKeys).
- **Why a dedicated `secrets` token scope.** `sm-unit` has to reach the
  ciphertext with a token, but an ordinary `full` token sits in agent,
  MCP and script configs. Ciphertext in or out therefore takes a browser
  session or a token minted with `scope: secrets`, whose allow-list is
  the `sm-unit` secret routes only. A leaked general-purpose token cannot
  download the corpus of ciphertext; a leaked secrets token can do nothing
  else, and what it downloads still needs a YubiKey to read.

## Alternatives considered

- **Mutable unit row plus an audit trail** — rejected: two stores that
  can disagree, and no way to prove which is right.
- **Ledger row per unit (quantity 1 per unit lot)** — rejected: every
  board would need its own lot, and receive/build flows would change.
- **Writing the -1 at individualisation time** — rejected: a board on the
  shelf would vanish from stock while physically on the shelf.

## References

- Source: `backend/app/domain/units/service.py`
- Source: `backend/app/domain/stock/service.py` (`unit_leaves_stock`, `unit_returns_to_stock`)
- Migrations: `backend/alembic/versions/0099_units_core.py`, `0100_object_codes_unit.py`, `0101_unit_secrets.py`, `0102_unit_abcl_snapshots.py`, `0103_api_token_scope.py`
- Source: `backend/app/domain/units/abcl.py` (ABCL build, snapshots, diff)
- Domain page: [units](../domain/units.md); API: [units](../api/units.md)
