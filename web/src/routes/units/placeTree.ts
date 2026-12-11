import type { Place } from "./types";

export type PlaceNode = { place: Place; depth: number };

/**
 * Flatten places into display order: each root (no parent, or a parent not
 * in the list — e.g. archived) followed by its descendants, depth-first,
 * siblings by name. The server refuses parent cycles; the `seen` set only
 * stops a bad row from looping the UI.
 */
export function flattenPlaces(places: readonly Place[]): PlaceNode[] {
  const byId = new Map(places.map(p => [p.id, p]));
  const children = new Map<string | null, Place[]>();
  for (const p of places) {
    const key = p.parent_place_id && byId.has(p.parent_place_id) ? p.parent_place_id : null;
    children.set(key, [...(children.get(key) ?? []), p]);
  }
  const out: PlaceNode[] = [];
  const seen = new Set<string>();
  const walk = (parent: string | null, depth: number) => {
    const kids = [...(children.get(parent) ?? [])].sort((a, b) => a.name.localeCompare(b.name));
    for (const p of kids) {
      if (seen.has(p.id)) continue;
      seen.add(p.id);
      out.push({ place: p, depth });
      walk(p.id, depth + 1);
    }
  };
  walk(null, 0);
  return out;
}

/** Ids of `placeId` and every place below it — not valid as its new parent. */
export function descendantIds(places: readonly Place[], placeId: string): Set<string> {
  const out = new Set<string>([placeId]);
  let grew = true;
  while (grew) {
    grew = false;
    for (const p of places) {
      if (p.parent_place_id && out.has(p.parent_place_id) && !out.has(p.id)) {
        out.add(p.id);
        grew = true;
      }
    }
  }
  return out;
}
