import { useMemo, useState, type FormEvent, type ReactNode } from "react";
import { Link } from "react-router-dom";
import { useMutation } from "@tanstack/react-query";
import { toast } from "sonner";
import { api, ApiError } from "@/lib/api";
import { formatDateTime } from "@/lib/format";
import { usePlaces, useStorageLocations, useUnit, useUnitAction, useInvalidateUnits } from "./data";
import { MoveDialog, StateDialog } from "./UnitDialogs";
import { useUnitContext } from "./context";
import { EffectiveWhereaboutsView } from "./Whereabouts";
import { IDENTIFIER_KINDS, IDENTIFIER_LABELS, STATE_PILL, type IdentifierKind, type UnitDetail } from "./types";

function Row({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="grid grid-cols-[9rem_1fr] gap-2 py-1">
      <dt className="text-muted">{label}</dt>
      <dd className="min-w-0 break-words">{children}</dd>
    </div>
  );
}

function ParentLink({ parentId }: { parentId: string }) {
  const { data } = useUnit(parentId);
  return (
    <Link to={`/units/${parentId}/contents`} className="text-accent hover:underline font-mono">
      {data?.code ?? "parent unit"}
    </Link>
  );
}

function AddIdentifier({ unit }: { unit: UnitDetail }) {
  const action = useUnitAction(unit.id, "identifiers");
  const [kind, setKind] = useState<IdentifierKind>("mcu_uid");
  const [value, setValue] = useState("");
  async function submit(e: FormEvent) {
    e.preventDefault();
    if (!value.trim()) return;
    try {
      await action.mutateAsync({ kind, value: value.trim() });
      setValue("");
      toast.success("Identifier added");
    } catch (err) {
      toast.error(err instanceof ApiError ? err.userMessage : "Request failed");
    }
  }
  return (
    <form onSubmit={submit} className="flex flex-wrap items-end gap-2 pt-2" aria-label="Add identifier">
      <div>
        <label className="label" htmlFor="unit-ident-kind">Kind</label>
        <select id="unit-ident-kind" className="input" value={kind} onChange={e => setKind(e.target.value as IdentifierKind)}>
          {IDENTIFIER_KINDS.map(k => <option key={k} value={k}>{IDENTIFIER_LABELS[k]}</option>)}
        </select>
      </div>
      <div className="flex-1 min-w-[12rem]">
        <label className="label" htmlFor="unit-ident-value">Value</label>
        <input id="unit-ident-value" className="input font-mono" value={value} onChange={e => setValue(e.target.value)} />
      </div>
      <button type="submit" className="btn" disabled={action.isPending || !value.trim()}>Add</button>
    </form>
  );
}

function EditDetails({ unit, onDone }: { unit: UnitDetail; onDone: () => void }) {
  const invalidate = useInvalidateUnits();
  const [hw, setHw] = useState(unit.hw_revision ?? "");
  const [note, setNote] = useState(unit.note ?? "");
  const save = useMutation({
    mutationFn: () =>
      api.patch(`/units/${unit.id}`, { hw_revision: hw.trim() || null, note: note.trim() || null }),
    onSuccess: () => {
      invalidate();
      onDone();
    },
    onError: err => toast.error(err instanceof ApiError ? err.userMessage : "Save failed"),
  });
  return (
    <form
      className="space-y-2"
      onSubmit={e => {
        e.preventDefault();
        save.mutate();
      }}
    >
      <div>
        <label className="label" htmlFor="unit-edit-hw">HW revision</label>
        <input id="unit-edit-hw" className="input" value={hw} onChange={e => setHw(e.target.value)} />
      </div>
      <div>
        <label className="label" htmlFor="unit-edit-note">Note</label>
        <textarea id="unit-edit-note" className="input" rows={3} value={note} onChange={e => setNote(e.target.value)} />
      </div>
      <div className="flex gap-2">
        <button type="submit" className="btn-primary" disabled={save.isPending}>Save</button>
        <button type="button" className="btn" onClick={onDone}>Cancel</button>
      </div>
    </form>
  );
}

/** Overview tab: state, firmware, whereabouts, provenance, identifiers. */
export default function UnitOverview() {
  const { unit } = useUnitContext();
  const { data: storageList } = useStorageLocations();
  const { data: placeList } = usePlaces();
  const storage = useMemo(() => new Map((storageList ?? []).map(s => [s.id, s])), [storageList]);
  const places = useMemo(() => new Map((placeList ?? []).map(p => [p.id, p])), [placeList]);
  const [dialog, setDialog] = useState<"state" | "move" | null>(null);
  const [editing, setEditing] = useState(false);

  return (
    <div className="grid gap-4 lg:grid-cols-2">
      <section className="card p-4 text-sm">
        <div className="flex items-center gap-2 mb-2">
          <h2 className="card-title">Status</h2>
          <div className="ml-auto flex gap-2">
            <button type="button" className="btn" onClick={() => setDialog("state")}>Change state</button>
            <button type="button" className="btn" onClick={() => setDialog("move")}>Move</button>
          </div>
        </div>
        <dl>
          <Row label="State"><span className={`pill ${STATE_PILL[unit.state] ?? ""}`}>{unit.state}</span></Row>
          <Row label="Kind">{unit.kind}</Row>
          <Row label="Firmware">{unit.fw_version ?? <span className="text-muted">—</span>}</Row>
          {unit.fw_image_sha256 && (
            <Row label="Image SHA-256"><span className="font-mono text-xs">{unit.fw_image_sha256}</span></Row>
          )}
          <Row label="Whereabouts">
            <EffectiveWhereaboutsView where={unit.effective_whereabouts} unit={unit} storage={storage} places={places} />
          </Row>
          <Row label="Inside">
            {unit.parent_unit_id ? <ParentLink parentId={unit.parent_unit_id} /> : <span className="text-muted">—</span>}
          </Row>
          <Row label="Source lot">
            {unit.source_lot_id ? (
              <Link to={`/lots/${unit.source_lot_id}/info`} className="text-accent hover:underline">Open lot</Link>
            ) : (
              <span className="text-muted">— (not counted in stock)</span>
            )}
          </Row>
          {unit.source_build_id && (
            <Row label="Source build">
              <Link to={`/builds/${unit.source_build_id}`} className="text-accent hover:underline">Open build</Link>
            </Row>
          )}
          <Row label="Created">{formatDateTime(unit.created_at)}</Row>
        </dl>
      </section>

      <section className="card p-4 text-sm">
        <div className="flex items-center gap-2 mb-2">
          <h2 className="card-title">Details</h2>
          {!editing && (
            <button type="button" className="btn ml-auto" onClick={() => setEditing(true)}>Edit</button>
          )}
        </div>
        {editing ? (
          <EditDetails unit={unit} onDone={() => setEditing(false)} />
        ) : (
          <dl>
            <Row label="HW revision">{unit.hw_revision ?? <span className="text-muted">—</span>}</Row>
            <Row label="Note">{unit.note ? <span className="whitespace-pre-wrap">{unit.note}</span> : <span className="text-muted">—</span>}</Row>
          </dl>
        )}
      </section>

      <section className="card p-4 text-sm lg:col-span-2">
        <h2 className="card-title mb-2">Identifiers</h2>
        {unit.identifiers.length === 0 ? (
          <p className="text-muted">No identifiers yet. MCU unique id, IMEI, ICCID and similar go here.</p>
        ) : (
          <table className="table">
            <thead><tr><th>Kind</th><th>Value</th></tr></thead>
            <tbody>
              {unit.identifiers.map(i => (
                <tr key={i.id}>
                  <td>{IDENTIFIER_LABELS[i.kind] ?? i.kind}</td>
                  <td className="font-mono">{i.value}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
        <AddIdentifier unit={unit} />
      </section>

      {dialog === "state" && <StateDialog unit={unit} open onClose={() => setDialog(null)} />}
      {dialog === "move" && <MoveDialog unit={unit} open onClose={() => setDialog(null)} />}
    </div>
  );
}
