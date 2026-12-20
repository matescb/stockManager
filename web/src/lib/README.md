# lib

Audience: engineer

Shared frontend infra: HTTP client, auth context, theme, query keys, mutations helper, formatters, bag-code parser, provider catalog key list, Zod schemas.

## Files

| File | What |
|---|---|
| `api.ts` | `get` / `post` / `patch` / `delete` / `upload`; envelope unwrap; `ApiError(status, body, msg)`; 401 redirect bus; `categoryToUserMessage` |
| `auth.tsx` | `AuthProvider`, `useAuth`, workspace switch, 401 listener |
| `theme.tsx` | `ThemeProvider`, `useTheme` (light / dark / system) |
| `categoryTree.ts` | Pure adjacency-list walks for the part-category tree (build / flatten / descendants / path) |
| `useCategories.ts` | The one `/categories` query — four screens used to fetch it independently |
| `queryKeys.ts` | Canonical key factories — `["ws", wsId, …]` shape |
| `mutations.ts` | `useApiMutation` wrapper + standard invalidation helpers |
| `schemas.ts` | Zod schemas mirroring API responses |
| `format.ts` | Date / money / quantity formatters (locale-pinned). `formatQuantity` is the single seam for every quantity the UI shows — see [quantities](../../../docs/frontend/quantities.md) |
| `bagCode.ts` | MIL-STD-130N parser + normaliser; produces the same signature the server computes |
| `bagCodeSegment.ts` | Field recovery for a bag code whose GS/RS separators were lost (value-shape scoring); parsing only, never touches the signature |
| `scan/serialLink.ts`, `scan/serialScanner.ts` | A scanner read directly over Web Serial (Bluetooth SPP): reconnect after sleep, one port shared by all tabs ([scanner doc](../../../docs/frontend/scanner.md#hand-scanners-keyboard-wedge)) |
| `scan/hub.ts` | The one hand-scanner listener: bursts to scans, handler layers, modal barriers, scan-aware fields ([scanner doc](../../../docs/frontend/scanner.md#hand-scanners-keyboard-wedge)) |
| `scan/resolve.ts` | What a scan names: classifies the text and asks `GET /api/scan/resolve` |
| `providerCatalog.ts` | Catalog vs spec custom-field key list (mirror of the server-side list) |
| `partType.ts` | How `part_type` is written on screen — `linked · DigiKey` for a provider-backed part |
| `cn.ts` | `cn(...)` className combiner |
| `useMediaQuery.ts` | `LG_VIEWPORT_QUERY` / `XL_VIEWPORT_QUERY` — the only place a Tailwind breakpoint is restated in TS, for the two places behaviour (not just styling) forks on width |
| `usePanelCollapse.ts` | Remembered collapse state for the app sidebar and the parts category rail — per workspace, same `localStorage` pattern as `DataTable` |
| `userDocs.ts` | In-app manual: loads the bundled `docs/user/` shelf, strips the H1 / `Audience:` line / screenshot placeholders, and enforces the doc-shelf link policy (`resolveDocHref`) |
| `changelog.ts` | Bounded `## `-section split of the bundled `CHANGELOG.md` for the About page's "Latest changes" |
| `*.test.ts`, `__dom__/`, `__fixtures__/` | Co-located unit / DOM tests + fixtures |

## Public surface

| Operation | Entry point |
|---|---|
| HTTP call | `api.ts::get` / `post` / `patch` / `delete` / `upload` |
| Build a query key | `queryKeys.ts::*` factories |
| Fetch the workspace's categories | `useCategories.ts::useCategories` — one query, don't add a fifth `/categories` fetch |
| Wire a mutation + invalidations | `mutations.ts::useApiMutation` |
| Parse a scanned bag code | `bagCode.ts` (default export / named parser) |
| Classify a key as catalog vs spec | `providerCatalog.ts` |
| Label a part's type | `partType.ts::partTypeLabel` |
| Load / link a manual page | `userDocs.ts::getDoc` / `listDocs` / `resolveDocHref` |

## Hard rules (this module)

1. **All HTTP goes through `api.ts`.** It sends `credentials: "include"`, unwraps the envelope, and throws `ApiError` on non-2xx. See [api-layer](../../../docs/frontend/api-layer.md).
2. **Query keys start with `["ws", wsId, …]`** so workspace switch invalidates everything tenant-scoped in one call. See [tanstack-patterns](../../../docs/frontend/tanstack-patterns.md).
3. **`bagCode.ts` normalisation order must match `backend/app/domain/parts/services/bag_signature.py`.** The signature is the only stable correlation key for re-scans. See [ADR-0006](../../../docs/adr/0006-bag-signature-normalization.md).
4. **`providerCatalog.ts` must mirror its server twin.** Catalog keys vs user specs split the Specs / Sourcing tabs. See [ADR-0007](../../../docs/adr/0007-provider-catalog-vs-spec-split.md).
5. **The in-app manual surfaces the end-user doc shelf and nothing else.** `userDocs.ts::resolveDocHref` blocks every relative link that leaves `docs/user/` — engineer pages, ADRs and runbooks render as plain text, not as links. Pinned by `lib/__tests__/userDocs.test.ts`.

## See also

- [api-layer](../../../docs/frontend/api-layer.md) — envelope unwrap, ApiError, `categoryToUserMessage`
- [tanstack-patterns](../../../docs/frontend/tanstack-patterns.md) — query keys, invalidation, `useApiMutation`
- [scanner](../../../docs/frontend/scanner.md) — how `bagCode.ts` plugs into ZXing / Scandit
- [auth-flow](../../../docs/frontend/auth-flow.md) — `AuthProvider`, workspace switch, 401 redirect bus

## Don't

- Don't `fetch` directly from a component — go through `api.ts` so the envelope, cookie, and 401 handling are uniform.
- Don't change `bagCode.ts` normalisation without changing the server side at the same time. The signature changes silently and breaks re-scan.
- Don't add a workspace-scoped query key that doesn't start with `["ws", wsId, …]` — workspace switch won't invalidate it.
- Don't interpolate a quantity raw, and never `parseInt` / `| 0` / `Math.floor` one. Quantity columns are `Numeric(18, 6)`; go through `format.ts::formatQuantity` (and `DataTable::quantityColumn` inside a table). See [quantities](../../../docs/frontend/quantities.md).
