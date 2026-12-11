# domain/units

Individually tracked items, their places and their append-only history.
Decisions: [ADR-0038](../../../../docs/adr/0038-units-tracked-items.md);
model: [docs/domain/units.md](../../../../docs/domain/units.md).

| File | What |
|---|---|
| `models.py` | `Place`, `Unit`, `UnitIdentifier`, `UnitEvent`; the kind/state literals |
| `schemas.py` | Request bodies for `/api/places` and `/api/units` |
| `payloads.py` | `fw_flashed` / `test_result` payload rules, called by `record_event`'s validation |
| `station.py` | `record_bench_event` — the bench kinds, required idempotency key and `occurred_at` window shared by the station route and MCP `record_unit_event` |
| `queries.py` | `search_units`, behind `GET /api/units` and MCP `search_units` |
| `abcl.py` | As-built configuration list: `build` (read-only tree), `take_snapshot` (frozen, immutable `unit_abcl_snapshots`), `diff`, `to_csv` |
| `service.py` | `record_event` (single writer of the cache), `apply_event`, `replay`, containment, whereabouts, the stock rule, creation, identifiers |

Rules:

1. Only `service.record_event` assigns `state`, `fw_*`,
   `storage_location_id`, `place_id`, `parent_unit_id`.
2. Never build a `StockEntry` here; call
   `domain/stock/service.py::unit_leaves_stock` / `unit_returns_to_stock`.
3. `unit_events` is append-only (DB trigger). Correct a mistake with a new
   event.
4. Every lookup filters by workspace; ids in payloads are resolved before
   they are stored.
