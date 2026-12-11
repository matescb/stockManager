# Units & Places

Audience: engineer

The `/units` and `/places` pages: the units list, the unit detail tabs, the places tree, and how a scanned unit code reaches a unit page. The model (event log, cached columns, stock rule) is in [`../domain/units.md`](../domain/units.md) and [ADR-0038](../adr/0038-units-tracked-items.md); the REST surface is in [`../api/units.md`](../api/units.md).

## Where the code lives

| File | Role |
|---|---|
| `web/src/routes/units/routes.tsx` | `unitRoutes()` — every route of the area; App.tsx mounts it with one line |
| `web/src/routes/units/tabs.tsx` | `UNIT_TABS` — the detail tabs, read by both the tab strip and the router |
| `web/src/routes/units/UnitsList.tsx` | List (DataTable), server-side filters, open-by-code, the Units/Places switch |
| `web/src/routes/units/UnitDetail.tsx` | Detail layout: header, tab strip, `<Outlet context={{ unit }}>` |
| `web/src/routes/units/UnitOverview.tsx` | State, firmware, effective whereabouts, provenance, identifiers + add, edit note / HW revision |
| `web/src/routes/units/UnitContents.tsx` | Installed children, install by code (typed or wedge-scanned), remove |
| `web/src/routes/units/UnitHistory.tsx` | Event log newest first, `eventSummary`, the hand-entry dialogs |
| `web/src/routes/units/UnitDialogs.tsx` | State / Move / Note / Modification dialogs, `DestinationField` |
| `web/src/routes/units/UnitSecretsTab.tsx` | Secrets tab: mounts `components/UnitSecretsPanel.tsx` (metadata + the `sm-unit` decrypt command; never the ciphertext) |
| `web/src/routes/units/abcl/` | ABCL tab: `UnitAbclView` (live tree, snapshots, diff, print, CSV / JSON) |
| `web/src/routes/units/PlacesList.tsx`, `PlaceDetail.tsx`, `PlaceForm.tsx`, `placeTree.ts` | Places tree, CRUD, units at a place |
| `web/src/routes/units/data.ts` | TanStack hooks, `useUnitAction`, invalidation |
| `web/src/routes/units/types.ts` | Response shapes and enumerations mirroring `domain/units/models.py` |
| `web/src/routes/units/scan.ts` | `codeFromScan` — label URL or bare code → code |

## Every write is an event

The page never edits `state`, `fw_*`, the whereabouts or the parent directly. Each dialog posts to a convenience route (`/state`, `/move`, `/install`, `/remove`, `/identifiers`, `/events`), and the server turns it into one `record_event` call. The only direct edit is `PATCH /api/units/{id}` for `note` and `hw_revision`.

```ts
// web/src/routes/units/data.ts
export function useUnitAction(unitId: string, route: string) {
  …
  mutationFn: body => api.post(`/units/${unitId}/${route}`, { idempotency_key: newIdempotencyKey(), ...body }),
  onSuccess: invalidate,
}
```

`install` and `remove` are posted on the PARENT with `child_unit_id`; the event lands on the child. Free-text events (`note`, `modification`) carry `payload.text`; the optional comment field of the other dialogs goes in the request's `comment`, which the server stores as `payload.comment`.

## Cache keys

| Key | Holds |
|---|---|
| `["ws", id, "units", filters]` | list |
| `["ws", id, "unit", unitId]` | detail (identifiers, children, `effective_whereabouts`) |
| `["ws", id, "unit", unitId, "events"]` | event log |
| `["ws", id, "places", …]` | places list and detail |

A unit event can change the unit, its parent's children and any list it appears in, so `useInvalidateUnits` drops the whole `units` and `unit` prefixes plus `lot` (the stock rule may have written a ledger row). Part names come from one `/parts/{id}` query per distinct part on screen (`usePartNames`), sharing the part-detail cache key.

## Adding a tab

Add one entry to `UNIT_TABS` in `tabs.tsx`: a path segment, a label and a `lazy()` component. The strip and the router both read the list, so App.tsx does not change. Tab components read the unit with `useUnitContext()` from `context.ts`. The Secrets and ABCL tabs are `UnitSecretsTab` and `abcl/UnitAbclView` (which reads `:unitId` from the route params, so it needs no wrapper).

## Whereabouts

The list shows a unit's own whereabouts: `in <parent code>` when installed, else the place or bin name, else `stock (no bin)` or `scrapped`. The detail page shows `effective_whereabouts`, which the server resolves through the parent chain, plus links to the parents it went through.

## Scanning

- `/c/:code` maps `entity_type: "unit"` to `/units/:id/overview` (`web/src/routes/codes/CodeResolve.tsx`). An unassigned blank sticker renders `AssignSticker.tsx`: a board sticker opens "A new board or device" (`UnitSticker.tsx` — with a lot it posts `/lots/{lot}/units` with the one code, without one `/units` with `part_id` + `code`), a bag sticker the bag flow, and either can switch.
- The units list has an open-by-code box; the Contents tab has an install-by-code box. Both also listen for a keyboard-wedge reader while the page is open (`useKeyboardWedge`) and pass the scan through `codeFromScan`, so a QR that encodes the `/c/<code>` URL works as well as a bare code. Both resolve with `GET /api/units/by-code/{code}`.

## Labels

`unit` is in `LABEL_ENTITY_TYPES` (`web/src/routes/labels/types.ts`) because the server's code entity types include it and seeds a default unit template; without it the template list fails its zod parse. The detail header's Print label action uses the default 50x30 unit template; the 10x5 mm "Board label 10x5, 6 across" roll template is seeded as a unit template too, for reprinting a board's label.

## Tests

`web/src/routes/units/__tests__/helpers.test.ts` (pure helpers) and `web/src/routes/units/__dom__/` (list, detail tabs through the real `unitRoutes()` table, dialogs, places). See [testing](testing.md).
