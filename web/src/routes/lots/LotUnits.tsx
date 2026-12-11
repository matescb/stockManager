/**
 * Lot → Units: the units individualised from this lot (ADR-0038) and the
 * "Label boards" dialog. `?label=1` opens the dialog on arrival — that is
 * how order receive and a build's output lot hand over to labelling;
 * `&state=assembled` pre-selects the state for build output.
 */
import { useState } from "react";
import { useOutletContext, useSearchParams } from "react-router-dom";
import { Tag } from "lucide-react";
import { formatQuantity } from "@/lib/format";
import type { Lot } from "@/types";
import LabelBoardsDialog, { useLotUnits } from "./LabelBoardsDialog";

export default function LotUnits() {
  const { lot } = useOutletContext<{ lot: Lot }>();
  const [params, setParams] = useSearchParams();
  const [open, setOpen] = useState(params.get("label") === "1");
  const { data } = useLotUnits(lot.id);
  const initialState = params.get("state") === "assembled" ? "assembled" : "received";

  function close() {
    setOpen(false);
    if (params.has("label")) {
      const next = new URLSearchParams(params);
      next.delete("label");
      next.delete("state");
      setParams(next, { replace: true });
    }
  }

  return (
    <div className="space-y-3 max-w-3xl">
      <div className="card p-4 flex items-center justify-between gap-3 text-sm">
        <div className="tabular-nums" data-testid="lot-units-summary">
          {data ? (
            <>
              <span className="text-muted">On hand:</span> {formatQuantity(data.summary.on_hand)}
              <span className="text-muted"> · units in stock:</span> {data.summary.units_in_stock}
              <span className="text-muted"> · all units:</span> {data.summary.units_total}
              <span className="text-muted"> · left to label:</span> {data.summary.available}
            </>
          ) : "Loading…"}
        </div>
        <button
          type="button"
          className="btn-primary inline-flex items-center gap-1"
          disabled={!data || data.summary.available === 0}
          onClick={() => setOpen(true)}
        >
          <Tag size={14} /> Label boards
        </button>
      </div>
      <div className="card overflow-hidden">
        <table className="table">
          <thead><tr><th>Code</th><th>Kind</th><th>State</th></tr></thead>
          <tbody>
            {(data?.units ?? []).map(u => (
              <tr key={u.id}>
                <td className="font-mono">{u.code ?? "—"}</td>
                <td>{u.kind}</td>
                <td>{u.state}</td>
              </tr>
            ))}
            {data && data.units.length === 0 && (
              <tr><td colSpan={3} className="text-muted">No units yet. Label boards to start tracking them one by one.</td></tr>
            )}
          </tbody>
        </table>
      </div>
      <LabelBoardsDialog lotId={lot.id} open={open} onClose={close} defaultState={initialState} />
    </div>
  );
}
