import { useState } from "react";
import { Link, NavLink } from "react-router-dom";
import { MapPin } from "lucide-react";
import EmptyState from "@/components/EmptyState";
import QueryStateBoundary from "@/components/QueryStateBoundary";
import { usePlaces } from "./data";
import PlaceFormDialog from "./PlaceForm";
import { flattenPlaces } from "./placeTree";
import { UnitsAreaNav } from "./UnitsList";

/** `/places` — customers, their sites, repair shops: a tree. */
export default function PlacesList() {
  const [archived, setArchived] = useState(false);
  const query = usePlaces({ archived });
  const [creating, setCreating] = useState(false);
  const nodes = flattenPlaces(query.data ?? []);
  return (
    <div>
      <UnitsAreaNav>
        <button
          type="button"
          className={"btn ml-auto " + (archived ? "border-accent/50 text-accent" : "")}
          aria-pressed={archived}
          onClick={() => setArchived(a => !a)}
        >
          Archived
        </button>
        <button type="button" className="btn-primary" onClick={() => setCreating(true)}>+ Place</button>
      </UnitsAreaNav>
      <h1 className="page-title mb-3">Places</h1>
      <QueryStateBoundary query={query} resourceLabel="places">
        {nodes.length === 0 ? (
          <EmptyState
            icon={MapPin}
            title={archived ? "No archived places" : "No places yet"}
            description="Places are where units go when they leave your storage: customers, their sites, repair shops."
            action={archived ? undefined : { label: "+ Place", onClick: () => setCreating(true) }}
          />
        ) : (
          <ul className="card divide-y divide-border text-sm" aria-label="Places">
            {nodes.map(({ place, depth }) => (
              <li key={place.id} className="p-2 flex items-center gap-2" style={{ paddingLeft: `${0.5 + depth * 1.5}rem` }}>
                <MapPin size={14} className="text-muted shrink-0" />
                <Link to={`/places/${place.id}`} className="text-accent hover:underline">{place.name}</Link>
                <span className="pill bg-panel2 text-muted">{place.kind}</span>
                {place.note && <span className="text-muted truncate">{place.note}</span>}
                <NavLink to={`/units?place_id=${place.id}`} className="ml-auto text-xs text-muted hover:text-text">
                  Units here
                </NavLink>
              </li>
            ))}
          </ul>
        )}
      </QueryStateBoundary>
      {creating && <PlaceFormDialog onClose={() => setCreating(false)} />}
    </div>
  );
}
