/**
 * The dialogs that write unit events. Each one posts to a convenience
 * route that the server turns into exactly one `record_event` call, so
 * the cached state on the unit and the event log never disagree.
 */
import { useState, type FormEvent } from "react";
import { toast } from "sonner";
import { ApiError } from "@/lib/api";
import { Modal } from "@/components/Modal";
import { usePlaces, useStorageLocations, useUnitAction } from "./data";
import { UNIT_STATES, type UnitDetail, type UnitState } from "./types";

type DialogProps = { unit: UnitDetail; open: boolean; onClose: () => void };

function errorText(e: unknown): string {
  return e instanceof ApiError ? e.userMessage : "Request failed";
}

function DialogButtons({ pending, label, onClose }: { pending: boolean; label: string; onClose: () => void }) {
  return (
    <div className="flex justify-end gap-2 pt-2">
      <button type="button" className="btn" onClick={onClose}>Cancel</button>
      <button type="submit" className="btn-primary" disabled={pending}>
        {pending ? "Saving…" : label}
      </button>
    </div>
  );
}

function CommentField({ id, value, onChange }: { id: string; value: string; onChange: (v: string) => void }) {
  return (
    <div>
      <label className="label" htmlFor={id}>Comment</label>
      <textarea id={id} className="input" rows={2} value={value} onChange={e => onChange(e.target.value)} />
    </div>
  );
}

/** `{comment}` when one was typed, otherwise nothing. */
function withComment(body: Record<string, unknown>, comment: string): Record<string, unknown> {
  return comment.trim() ? { ...body, comment: comment.trim() } : body;
}

export function StateDialog({ unit, open, onClose }: DialogProps) {
  const action = useUnitAction(unit.id, "state");
  const [state, setState] = useState<UnitState>(unit.state);
  const [comment, setComment] = useState("");
  async function submit(e: FormEvent) {
    e.preventDefault();
    try {
      await action.mutateAsync(withComment({ state }, comment));
      toast.success(`State set to ${state}`);
      onClose();
    } catch (err) {
      toast.error(errorText(err));
    }
  }
  return (
    <Modal open={open} onClose={onClose} title="Change state" size="sm">
      <form onSubmit={submit} className="space-y-3">
        <div>
          <label className="label" htmlFor="unit-state-to">New state</label>
          <select id="unit-state-to" className="input" value={state} onChange={e => setState(e.target.value as UnitState)}>
            {UNIT_STATES.map(s => <option key={s} value={s}>{s}</option>)}
          </select>
        </div>
        <CommentField id="unit-state-comment" value={comment} onChange={setComment} />
        <DialogButtons pending={action.isPending} label="Change state" onClose={onClose} />
      </form>
    </Modal>
  );
}

/**
 * A destination: one of the owner's storage locations or a place.
 * `allowStock` adds "owner's stock, no bin" (used when removing a child).
 */
export function DestinationField({
  id,
  value,
  onChange,
  allowStock = false,
}: {
  id: string;
  value: string;
  onChange: (v: string) => void;
  allowStock?: boolean;
}) {
  const { data: storage } = useStorageLocations();
  const { data: places } = usePlaces();
  return (
    <div>
      <label className="label" htmlFor={id}>Destination</label>
      <select id={id} className="input" required={!allowStock} value={value} onChange={e => onChange(e.target.value)}>
        <option value="">{allowStock ? "Owner's stock (no bin)" : "— select —"}</option>
        <optgroup label="Storage">
          {(storage ?? []).filter(s => !s.archived_at).map(s => (
            <option key={s.id} value={`storage:${s.id}`}>{s.name}</option>
          ))}
        </optgroup>
        <optgroup label="Places">
          {(places ?? []).map(p => (
            <option key={p.id} value={`place:${p.id}`}>{p.name} ({p.kind})</option>
          ))}
        </optgroup>
      </select>
    </div>
  );
}

/** `"storage:<id>"` / `"place:<id>"` / `""` → request body fields. */
export function destinationBody(value: string): Record<string, string> {
  const [kind, id] = value.split(":");
  if (kind === "storage" && id) return { storage_location_id: id };
  if (kind === "place" && id) return { place_id: id };
  return {};
}

export function MoveDialog({ unit, open, onClose }: DialogProps) {
  const action = useUnitAction(unit.id, "move");
  const [dest, setDest] = useState("");
  const [comment, setComment] = useState("");
  async function submit(e: FormEvent) {
    e.preventDefault();
    try {
      await action.mutateAsync(withComment(destinationBody(dest), comment));
      toast.success("Unit moved");
      onClose();
    } catch (err) {
      toast.error(errorText(err));
    }
  }
  return (
    <Modal open={open} onClose={onClose} title="Move unit" size="sm">
      {unit.parent_unit_id ? (
        <p className="text-sm text-muted">
          This unit is installed in another unit. Remove it from its parent (on the
          parent's Contents tab) before moving it.
        </p>
      ) : (
        <form onSubmit={submit} className="space-y-3">
          <DestinationField id="unit-move-dest" value={dest} onChange={setDest} />
          <CommentField id="unit-move-comment" value={comment} onChange={setComment} />
          <DialogButtons pending={action.isPending} label="Move" onClose={onClose} />
        </form>
      )}
    </Modal>
  );
}

/** A free-text event: a `note`, or a `modification` (rework, bodge wire, …). */
export function TextEventDialog({ unit, open, onClose, kind }: DialogProps & { kind: "note" | "modification" }) {
  const action = useUnitAction(unit.id, "events");
  const [text, setText] = useState("");
  const title = kind === "note" ? "Add note" : "Record modification";
  async function submit(e: FormEvent) {
    e.preventDefault();
    try {
      await action.mutateAsync({ kind, payload: { text: text.trim() } });
      toast.success(kind === "note" ? "Note added" : "Modification recorded");
      setText("");
      onClose();
    } catch (err) {
      toast.error(errorText(err));
    }
  }
  return (
    <Modal open={open} onClose={onClose} title={title} size="sm">
      <form onSubmit={submit} className="space-y-3">
        <div>
          <label className="label" htmlFor={`unit-${kind}-text`}>
            {kind === "note" ? "Note" : "What was changed"}
          </label>
          <textarea
            id={`unit-${kind}-text`}
            className="input"
            rows={4}
            required
            value={text}
            onChange={e => setText(e.target.value)}
          />
        </div>
        <DialogButtons pending={action.isPending} label={title} onClose={onClose} />
      </form>
    </Modal>
  );
}
