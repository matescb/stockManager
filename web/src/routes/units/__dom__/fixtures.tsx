/** Shared fixtures and a tiny fake backend for the units DOM tests. */
import type { ReactNode } from "react";
import { render } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { vi } from "vitest";
import { ConfirmDialogProvider } from "@/components/ConfirmDialog";
import type { Place, Unit, UnitDetail, UnitEvent } from "../types";

export const apiGet = vi.fn();
export const apiPost = vi.fn();
export const apiPatch = vi.fn();

export const unit = (over: Partial<Unit> = {}): Unit => ({
  id: "u-1",
  code: "7K2M9QX4",
  part_id: "part-1",
  kind: "device",
  hw_revision: "B",
  state: "deployed",
  source_lot_id: null,
  source_order_entry_id: null,
  source_build_id: null,
  storage_location_id: null,
  place_id: "pl-1",
  parent_unit_id: null,
  fw_version: "1.4.2",
  fw_image_sha256: null,
  note: null,
  archived_at: null,
  created_at: "2026-11-01T10:00:00Z",
  ...over,
});

export const detail = (over: Partial<UnitDetail> = {}): UnitDetail => ({
  ...unit(),
  identifiers: [{ id: "i-1", kind: "imei", value: "356789012345678" }],
  children: [],
  effective_whereabouts: { storage_location_id: null, place_id: "pl-1", via_parent_unit_ids: [] },
  ...over,
});

export const PLACES: Place[] = [
  { id: "pl-1", name: "Acme Water", kind: "customer", parent_place_id: null, note: null, archived_at: null },
  { id: "pl-2", name: "Pump station 3", kind: "site", parent_place_id: "pl-1", note: null, archived_at: null },
];

export const STORAGE = [
  { id: "st-1", name: "Shelf A", description: null, single_part_only: false, existing_parts_only: false, is_full: false, archived_at: null },
];

export const event = (seq: number, kind: UnitEvent["kind"], payload: Record<string, unknown>): UnitEvent => ({
  id: `e-${seq}`,
  seq,
  unit_id: "u-1",
  kind,
  payload,
  occurred_at: `2026-11-0${seq}T10:00:00Z`,
  recorded_at: `2026-11-0${seq}T10:00:00Z`,
  actor_user_id: "usr",
  actor_token_id: null,
  station: null,
  idempotency_key: null,
  stock_entry_id: null,
});

/** Route GETs by path; `extra` wins over the defaults. */
export function fakeBackend(extra: Record<string, unknown> = {}) {
  const table: Record<string, unknown> = {
    "/storage": STORAGE,
    "/places": PLACES,
    "/parts/part-1": { id: "part-1", name: "Gateway v2", mpn: "GW-2" },
    "/parts/part-2": { id: "part-2", name: "LTE modem", mpn: "BG95" },
    ...extra,
  };
  apiGet.mockImplementation(async (path: string) => {
    const bare = path.split("?")[0];
    if (bare in table) return table[bare];
    throw new Error(`unexpected GET ${path}`);
  });
}

export function renderRoutes(initial: string, routes: ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <ConfirmDialogProvider>
        <MemoryRouter initialEntries={[initial]}>
          <Routes>{routes}</Routes>
        </MemoryRouter>
      </ConfirmDialogProvider>
    </QueryClientProvider>,
  );
}

export { Route };

/**
 * Load every lazy chunk of the area up front. The first lazy() resolve
 * otherwise pays the module transform inside a findBy timeout, which is
 * slow on a loaded machine.
 */
export async function preloadUnitChunks(): Promise<void> {
  await Promise.all([
    import("../UnitsList"),
    import("../UnitDetail"),
    import("../UnitOverview"),
    import("../UnitContents"),
    import("../UnitHistory"),
    import("../UnitSecretsTab"),
    import("../abcl/UnitAbclView"),
    import("../PlacesList"),
    import("../PlaceDetail"),
  ]);
}
