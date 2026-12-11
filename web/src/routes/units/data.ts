/**
 * Queries and mutations for the units area. Every key is workspace-scoped
 * (`["ws", wsId, …]`) and every request goes through `lib/api.ts`.
 *
 * Cache keys:
 *   ["ws", id, "units", filters]          list
 *   ["ws", id, "unit", unitId]            detail (identifiers, children, whereabouts)
 *   ["ws", id, "unit", unitId, "events"]  event log
 *   ["ws", id, "places", …]               places list / detail
 *
 * A unit mutation can change the unit, its parent, its children and any
 * list it appears in, so `invalidateUnits` drops the whole "units" and
 * "unit" prefixes rather than guessing which entries moved.
 */
import { useMemo } from "react";
import { useMutation, useQueries, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import { useWsKey, wsKeyOf } from "@/lib/queryKeys";
import type { Part, StorageLocation } from "@/types";
import {
  unitListQuery,
  type EventPostResult,
  type Place,
  type Unit,
  type UnitDetail,
  type UnitEvent,
  type UnitFilters,
} from "./types";

export function useUnits(filters: UnitFilters) {
  return useQuery({
    queryKey: useWsKey("units", filters),
    queryFn: ({ signal }) => api.get<Unit[]>(`/units?${unitListQuery(filters)}`, { signal }),
  });
}

export function useUnit(unitId: string | undefined) {
  return useQuery({
    queryKey: useWsKey("unit", unitId),
    enabled: !!unitId,
    queryFn: ({ signal }) => api.get<UnitDetail>(`/units/${unitId}`, { signal }),
  });
}

export function useUnitEvents(unitId: string | undefined) {
  return useQuery({
    queryKey: useWsKey("unit", unitId, "events"),
    enabled: !!unitId,
    queryFn: ({ signal }) => api.get<UnitEvent[]>(`/units/${unitId}/events`, { signal }),
  });
}

export function usePlaces(opts: { archived?: boolean } = {}) {
  const archived = opts.archived ?? false;
  return useQuery({
    queryKey: useWsKey("places", { archived }),
    queryFn: ({ signal }) =>
      api.get<Place[]>(`/places?limit=1000${archived ? "&archived=true" : ""}`, { signal }),
  });
}

export function usePlace(placeId: string | undefined) {
  return useQuery({
    queryKey: useWsKey("places", "detail", placeId),
    enabled: !!placeId,
    queryFn: ({ signal }) => api.get<Place>(`/places/${placeId}`, { signal }),
  });
}

export function useStorageLocations() {
  return useQuery({
    queryKey: useWsKey("storage"),
    queryFn: ({ signal }) => api.get<StorageLocation[]>("/storage", { signal }),
  });
}

/**
 * Part names for the distinct part ids on screen. One `/parts/{id}` query
 * per distinct part — a page of units usually names a handful of parts,
 * and the parts list endpoint has no id filter. Shares the part-detail
 * cache key, so a part already open elsewhere costs nothing.
 */
export function usePartNames(partIds: readonly (string | null)[]): Map<string, Part> {
  const ids = useMemo(
    () => Array.from(new Set(partIds.filter((x): x is string => !!x))).sort(),
    [partIds],
  );
  const { workspaceId } = useAuth();
  const results = useQueries({
    queries: ids.map(id => ({
      queryKey: wsKeyOf(workspaceId, "part", id),
      queryFn: ({ signal }: { signal: AbortSignal }) => api.get<Part>(`/parts/${id}`, { signal }),
      staleTime: 60_000,
    })),
  });
  const map = new Map<string, Part>();
  results.forEach((r, i) => {
    if (r.data) map.set(ids[i], r.data);
  });
  return map;
}

/** Invalidate every unit list and detail in the active workspace. */
export function useInvalidateUnits() {
  const qc = useQueryClient();
  const { workspaceId } = useAuth();
  return () => {
    qc.invalidateQueries({ queryKey: wsKeyOf(workspaceId, "units") });
    qc.invalidateQueries({ queryKey: wsKeyOf(workspaceId, "unit") });
    // The stock rule can write a ledger row when a unit leaves or returns.
    qc.invalidateQueries({ queryKey: wsKeyOf(workspaceId, "lot") });
  };
}

/**
 * POST to one of the unit's event-writing routes (`/events`, `/move`,
 * `/state`, `/install`, `/remove`, `/identifiers`). Each submit carries
 * its own idempotency key, so a request the browser or a proxy replays
 * records one event, not two. Callers disable their submit button while
 * `isPending` to stop a double-click from making two submits.
 */
export function useUnitAction(unitId: string, route: string) {
  const invalidate = useInvalidateUnits();
  return useMutation({
    mutationFn: (body: Record<string, unknown>) =>
      api.post<EventPostResult>(`/units/${unitId}/${route}`, {
        idempotency_key: newIdempotencyKey(),
        ...body,
      }),
    onSuccess: invalidate,
  });
}

export function useInvalidatePlaces() {
  const qc = useQueryClient();
  const { workspaceId } = useAuth();
  return () => qc.invalidateQueries({ queryKey: wsKeyOf(workspaceId, "places") });
}

function newIdempotencyKey(): string {
  const c = globalThis.crypto;
  if (c && typeof c.randomUUID === "function") return `web-${c.randomUUID()}`;
  return `web-${Date.now()}-${Math.random().toString(36).slice(2)}`;
}
