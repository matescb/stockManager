import { useState, type FormEvent } from "react";
import { Link } from "react-router-dom";
import { toast } from "sonner";
import { api, ApiError } from "@/lib/api";
import { Modal } from "@/components/Modal";
import { useKeyboardWedge } from "@/components/scanner/useKeyboardWedge";
import { usePartNames, useUnitAction } from "./data";
import { useUnitContext } from "./context";
import { DestinationField, destinationBody } from "./UnitDialogs";
import { codeFromScan } from "./scan";
import { STATE_PILL, type Unit, type UnitDetail } from "./types";

function errorText(e: unknown): string {
  return e instanceof ApiError ? e.userMessage : "Request failed";
}

/**
 * Install a child by its code: typed into the box, or scanned with a
 * keyboard-wedge reader while this tab is open. The code is resolved with
 * `/units/by-code`, then `POST /units/{parent}/install` writes the
 * `installed` event on the child.
 */
function InstallChild({ parent }: { parent: UnitDetail }) {
  const install = useUnitAction(parent.id, "install");
  const [code, setCode] = useState("");
  async function installCode(raw: string) {
    const value = codeFromScan(raw);
    if (!value) return;
    let child: UnitDetail;
    try {
      child = await api.get<UnitDetail>(`/units/by-code/${encodeURIComponent(value)}`);
    } catch (e) {
      toast.error(e instanceof ApiError && e.status === 404 ? `No unit is labelled ${value}` : errorText(e));
      return;
    }
    if (child.id === parent.id) {
      toast.error("A unit cannot be installed in itself");
      return;
    }
    try {
      await install.mutateAsync({ child_unit_id: child.id });
      toast.success(`Installed ${child.code ?? value}`);
      setCode("");
    } catch (e) {
      toast.error(errorText(e));
    }
  }
  useKeyboardWedge(raw => void installCode(raw));
  function submit(e: FormEvent) {
    e.preventDefault();
    void installCode(code);
  }
  return (
    <form onSubmit={submit} className="flex flex-wrap items-end gap-2" aria-label="Install a unit">
      <div className="flex-1 min-w-[12rem]">
        <label className="label" htmlFor="unit-install-code">Install by code</label>
        <input
          id="unit-install-code"
          className="input font-mono"
          placeholder="Scan or type the child's code"
          value={code}
          onChange={e => setCode(e.target.value)}
        />
      </div>
      <button type="submit" className="btn-primary" disabled={install.isPending || !code.trim()}>
        Install
      </button>
    </form>
  );
}

function RemoveChildDialog({ parent, child, onClose }: { parent: UnitDetail; child: Unit; onClose: () => void }) {
  const remove = useUnitAction(parent.id, "remove");
  const [dest, setDest] = useState("");
  async function submit(e: FormEvent) {
    e.preventDefault();
    try {
      await remove.mutateAsync({ child_unit_id: child.id, ...destinationBody(dest) });
      toast.success(`Removed ${child.code ?? "unit"}`);
      onClose();
    } catch (err) {
      toast.error(errorText(err));
    }
  }
  return (
    <Modal open onClose={onClose} title={`Remove ${child.code ?? "unit"}`} size="sm">
      <form onSubmit={submit} className="space-y-3">
        <p className="text-sm text-muted">
          Where does the removed unit go? Back to stock or a bin returns it to the owner's
          inventory; a place keeps it out of stock.
        </p>
        <DestinationField id="unit-remove-dest" value={dest} onChange={setDest} allowStock />
        <div className="flex justify-end gap-2 pt-2">
          <button type="button" className="btn" onClick={onClose}>Cancel</button>
          <button type="submit" className="btn-danger" disabled={remove.isPending}>Remove</button>
        </div>
      </form>
    </Modal>
  );
}

/** Contents tab: the units installed in this one. */
export default function UnitContents() {
  const { unit } = useUnitContext();
  const parts = usePartNames(unit.children.map(c => c.part_id));
  const [removing, setRemoving] = useState<Unit | null>(null);
  return (
    <div className="space-y-4">
      <section className="card p-4 text-sm">
        <h2 className="card-title mb-2">Installed units</h2>
        {unit.children.length === 0 ? (
          <p className="text-muted">Nothing is installed in this unit.</p>
        ) : (
          <table className="table">
            <thead>
              <tr><th>Serial</th><th>Part</th><th>Kind</th><th>State</th><th>Firmware</th><th /></tr>
            </thead>
            <tbody>
              {unit.children.map(c => (
                <tr key={c.id}>
                  <td>
                    <Link to={`/units/${c.id}/overview`} className="text-accent hover:underline font-mono">
                      {c.code ?? c.id}
                    </Link>
                  </td>
                  <td>{c.part_id ? parts.get(c.part_id)?.name ?? "…" : "—"}</td>
                  <td>{c.kind}</td>
                  <td><span className={`pill ${STATE_PILL[c.state] ?? ""}`}>{c.state}</span></td>
                  <td>{c.fw_version ?? "—"}</td>
                  <td className="text-right">
                    <button type="button" className="btn" onClick={() => setRemoving(c)}>Remove</button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </section>
      <section className="card p-4 text-sm">
        <InstallChild parent={unit} />
      </section>
      {removing && <RemoveChildDialog parent={unit} child={removing} onClose={() => setRemoving(null)} />}
    </div>
  );
}
