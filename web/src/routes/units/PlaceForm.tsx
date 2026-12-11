import { useState, type FormEvent } from "react";
import { toast } from "sonner";
import { api, ApiError } from "@/lib/api";
import { Modal } from "@/components/Modal";
import { useInvalidatePlaces, usePlaces } from "./data";
import { descendantIds } from "./placeTree";
import { PLACE_KINDS, type Place, type PlaceKind } from "./types";

/** Create (no `place`) or edit a place. */
export default function PlaceFormDialog({
  place,
  defaultParentId,
  onClose,
  onSaved,
}: {
  place?: Place;
  defaultParentId?: string;
  onClose: () => void;
  onSaved?: (p: Place) => void;
}) {
  const { data: places } = usePlaces();
  const invalidate = useInvalidatePlaces();
  const [name, setName] = useState(place?.name ?? "");
  const [kind, setKind] = useState<PlaceKind>(place?.kind ?? (defaultParentId ? "site" : "customer"));
  const [parent, setParent] = useState(place?.parent_place_id ?? defaultParentId ?? "");
  const [note, setNote] = useState(place?.note ?? "");
  const [pending, setPending] = useState(false);
  const blocked = place ? descendantIds(places ?? [], place.id) : new Set<string>();

  async function submit(e: FormEvent) {
    e.preventDefault();
    setPending(true);
    const body = {
      name: name.trim(),
      kind,
      parent_place_id: parent || null,
      note: note.trim() || null,
    };
    try {
      const saved = place
        ? await api.patch<Place>(`/places/${place.id}`, body)
        : await api.post<Place>("/places", body);
      invalidate();
      toast.success(place ? "Place saved" : "Place created");
      onSaved?.(saved);
      onClose();
    } catch (err) {
      toast.error(err instanceof ApiError ? err.userMessage : "Save failed");
    } finally {
      setPending(false);
    }
  }

  return (
    <Modal open onClose={onClose} title={place ? "Edit place" : "New place"} size="sm">
      <form onSubmit={submit} className="space-y-3">
        <div>
          <label className="label" htmlFor="place-name">Name *</label>
          <input id="place-name" className="input" required value={name} onChange={e => setName(e.target.value)} />
        </div>
        <div>
          <label className="label" htmlFor="place-kind">Kind</label>
          <select id="place-kind" className="input" value={kind} onChange={e => setKind(e.target.value as PlaceKind)}>
            {PLACE_KINDS.map(k => <option key={k} value={k}>{k}</option>)}
          </select>
        </div>
        <div>
          <label className="label" htmlFor="place-parent">Inside</label>
          <select id="place-parent" className="input" value={parent} onChange={e => setParent(e.target.value)}>
            <option value="">— top level —</option>
            {(places ?? []).filter(p => !blocked.has(p.id)).map(p => (
              <option key={p.id} value={p.id}>{p.name} ({p.kind})</option>
            ))}
          </select>
        </div>
        <div>
          <label className="label" htmlFor="place-note">Note</label>
          <textarea id="place-note" className="input" rows={2} value={note} onChange={e => setNote(e.target.value)} />
        </div>
        <div className="flex justify-end gap-2 pt-2">
          <button type="button" className="btn" onClick={onClose}>Cancel</button>
          <button type="submit" className="btn-primary" disabled={pending || !name.trim()}>
            {place ? "Save" : "Create"}
          </button>
        </div>
      </form>
    </Modal>
  );
}
