import { useMemo, useState } from "react";
import { Link, useParams } from "react-router-dom";
import { useMutation } from "@tanstack/react-query";
import { toast } from "sonner";
import { api, ApiError } from "@/lib/api";
import EntityHeader from "@/components/EntityHeader";
import { useConfirm } from "@/components/ConfirmDialog";
import { useInvalidatePlaces, usePartNames, usePlace, usePlaces, useUnits } from "./data";
import PlaceFormDialog from "./PlaceForm";
import { STATE_PILL } from "./types";

/** `/places/:placeId` — the place, its sub-places, and the units there now. */
export default function PlaceDetail() {
  const { placeId } = useParams<{ placeId: string }>();
  const { data: place, isError, error } = usePlace(placeId);
  const { data: allPlaces } = usePlaces();
  const units = useUnits({ place_id: placeId });
  const parts = usePartNames((units.data ?? []).map(u => u.part_id));
  const invalidate = useInvalidatePlaces();
  const confirm = useConfirm();
  const [editing, setEditing] = useState(false);
  const [addingSite, setAddingSite] = useState(false);
  const subPlaces = useMemo(
    () => (allPlaces ?? []).filter(p => p.parent_place_id === placeId),
    [allPlaces, placeId],
  );
  const archive = useMutation({
    mutationFn: (restore: boolean) =>
      api.post(`/places/${placeId}/${restore ? "restore" : "archive"}`),
    onSuccess: () => invalidate(),
    onError: err => toast.error(err instanceof ApiError ? err.userMessage : "Request failed"),
  });

  if (isError) {
    return <div className="text-danger text-sm p-4">Failed to load place. {error instanceof ApiError ? error.userMessage : ""}</div>;
  }
  if (!place) return <div className="text-muted">Loading…</div>;
  const parent = place.parent_place_id ? allPlaces?.find(p => p.id === place.parent_place_id) : undefined;

  async function toggleArchive() {
    if (!place) return;
    const restore = !!place.archived_at;
    if (!restore && !(await confirm({ message: `Archive ${place.name}? Units stay where they are.` }))) return;
    archive.mutate(restore);
  }

  return (
    <div className="space-y-4">
      <EntityHeader
        breadcrumb={
          <span>
            <Link to="/places" className="hover:underline">Places</Link>
            {parent && <> / <Link to={`/places/${parent.id}`} className="hover:underline">{parent.name}</Link></>}
          </span>
        }
        title={place.name}
        subtitle={<span>{place.kind}{place.archived_at ? " · archived" : ""}</span>}
        actions={
          <div className="flex gap-2">
            <button type="button" className="btn" onClick={() => setEditing(true)}>Edit</button>
            <button type="button" className="btn" onClick={() => setAddingSite(true)}>+ Sub-place</button>
            <button type="button" className="btn" disabled={archive.isPending} onClick={() => void toggleArchive()}>
              {place.archived_at ? "Restore" : "Archive"}
            </button>
          </div>
        }
      />
      {place.note && <p className="card p-3 text-sm whitespace-pre-wrap">{place.note}</p>}
      {subPlaces.length > 0 && (
        <section className="card p-4 text-sm">
          <h2 className="card-title mb-2">Sub-places</h2>
          <ul className="space-y-1">
            {subPlaces.map(p => (
              <li key={p.id}>
                <Link to={`/places/${p.id}`} className="text-accent hover:underline">{p.name}</Link>{" "}
                <span className="text-muted">({p.kind})</span>
              </li>
            ))}
          </ul>
        </section>
      )}
      <section className="card p-4 text-sm">
        <h2 className="card-title mb-2">Units here</h2>
        {(units.data ?? []).length === 0 ? (
          <p className="text-muted">{units.data ? "No units are at this place." : "Loading…"}</p>
        ) : (
          <table className="table">
            <thead><tr><th>Serial</th><th>Part</th><th>Kind</th><th>State</th><th>Firmware</th></tr></thead>
            <tbody>
              {(units.data ?? []).map(u => (
                <tr key={u.id}>
                  <td>
                    <Link to={`/units/${u.id}/overview`} className="text-accent hover:underline font-mono">{u.code ?? u.id}</Link>
                  </td>
                  <td>{u.part_id ? parts.get(u.part_id)?.name ?? "…" : "—"}</td>
                  <td>{u.kind}</td>
                  <td><span className={`pill ${STATE_PILL[u.state] ?? ""}`}>{u.state}</span></td>
                  <td>{u.fw_version ?? "—"}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
        <p className="text-xs text-muted mt-2">
          Units directly at this place. Units installed inside them are listed on each device's Contents tab.
        </p>
      </section>
      {editing && <PlaceFormDialog place={place} onClose={() => setEditing(false)} />}
      {addingSite && <PlaceFormDialog defaultParentId={place.id} onClose={() => setAddingSite(false)} />}
    </div>
  );
}
