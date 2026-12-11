import { Link } from "react-router-dom";
import type { StorageLocation } from "@/types";
import type { EffectiveWhereabouts, Place, Unit } from "./types";

type Lookups = {
  storage: ReadonlyMap<string, StorageLocation>;
  places: ReadonlyMap<string, Place>;
};

/** Plain-text whereabouts of a list row, for sorting and CSV export. */
export function whereaboutsText(
  unit: Unit,
  { storage, places }: Lookups,
  unitsById: ReadonlyMap<string, Unit>,
): string {
  if (unit.parent_unit_id) {
    const parent = unitsById.get(unit.parent_unit_id);
    return `in ${parent?.code ?? "another unit"}`;
  }
  if (unit.place_id) return places.get(unit.place_id)?.name ?? "a place";
  if (unit.storage_location_id) return storage.get(unit.storage_location_id)?.name ?? "storage";
  if (unit.state === "scrapped") return "scrapped";
  return "stock (no bin)";
}

/**
 * Where a unit effectively is: its own bin or place, or — when it sits
 * inside another unit — wherever the top of its parent chain is. The
 * server walks the chain (`effective_whereabouts`); this only names it.
 */
export function EffectiveWhereaboutsView({
  where,
  unit,
  storage,
  places,
}: Lookups & { where: EffectiveWhereabouts; unit: Unit }) {
  const via = where.via_parent_unit_ids;
  let target;
  if (where.place_id) {
    target = (
      <Link className="text-accent hover:underline" to={`/places/${where.place_id}`}>
        {places.get(where.place_id)?.name ?? "Place"}
      </Link>
    );
  } else if (where.storage_location_id) {
    target = (
      <Link
        className="text-accent hover:underline"
        to={`/storage/${where.storage_location_id}/info`}
      >
        {storage.get(where.storage_location_id)?.name ?? "Storage location"}
      </Link>
    );
  } else if (unit.state === "scrapped") {
    target = <span className="text-muted">Scrapped</span>;
  } else {
    target = <span className="text-muted">In stock, no bin recorded</span>;
  }
  return (
    <span data-testid="effective-whereabouts">
      {target}
      {via.length > 0 && (
        <span className="text-muted">
          {" "}
          (via{" "}
          {via.map((id, i) => (
            <span key={id}>
              {i > 0 && " › "}
              <Link className="text-accent hover:underline" to={`/units/${id}/overview`}>
                {via.length === 1 ? "parent unit" : `parent ${i + 1}`}
              </Link>
            </span>
          ))}
          )
        </span>
      )}
    </span>
  );
}
