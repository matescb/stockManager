/**
 * "Label boards": scan pre-printed unit labels one after another to turn
 * pieces of a lot into tracked units (ADR-0038 intake,
 * `POST /api/lots/{id}/units`). Codes are collected locally with a running
 * count against what the lot still has un-labelled, then posted in one
 * request on Finish. The server writes no stock ledger row.
 *
 * Re-posting after a lost response is safe: codes already bound to this
 * lot's units come back under `existing` and create nothing.
 */
import { useCallback, useEffect, useMemo, useState } from "react";
import type React from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Camera, CameraOff, Keyboard, X } from "lucide-react";
import { toast } from "sonner";
import { Modal } from "@/components/Modal";
import Scanner, { type ScanResult } from "@/components/scanner/Scanner";
import { useKeyboardWedge } from "@/components/scanner/useKeyboardWedge";
import { playScanSound, primeScanAudio } from "@/components/scanner/scanSounds";
import { api, ApiError } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import { useWsKey, wsKeyOf } from "@/lib/queryKeys";
import { codeFromScan } from "@/lib/unitCode";

export type LotUnitsSummary = {
  on_hand: number;
  units_in_stock: number;
  units_total: number;
  available: number;
};
export type LotUnit = { id: string; code: string | null; state: string; kind: string };
export type LotUnitsResponse = { lot_id: string; summary: LotUnitsSummary; units: LotUnit[] };
type IntakeResponse = { created: LotUnit[]; existing: LotUnit[]; summary: LotUnitsSummary };

const UNIT_KINDS = ["board", "device", "module", "sim", "other"] as const;
const INTAKE_STATES = ["received", "assembled", "flashed", "tested"] as const;
const SYMBOLOGIES = ["QR", "DataMatrix", "Code128"] as const;

type Feedback = { tone: "ok" | "error"; text: string } | null;

type Props = {
  lotId: string;
  open: boolean;
  onClose: () => void;
  /** Build output boards usually arrive assembled. */
  defaultState?: (typeof INTAKE_STATES)[number];
};

function errorBody(e: unknown): Record<string, unknown> {
  return e instanceof ApiError && e.body ? (e.body as unknown as Record<string, unknown>) : {};
}

export function useLotUnits(lotId: string) {
  return useQuery({
    queryKey: useWsKey("lot", lotId, "units"),
    queryFn: ({ signal }) => api.get<LotUnitsResponse>(`/lots/${lotId}/units`, { signal }),
  });
}

export default function LabelBoardsDialog({ lotId, open, onClose, defaultState = "received" }: Props) {
  const qc = useQueryClient();
  const { workspaceId } = useAuth();
  const { data } = useLotUnits(lotId);
  const [pending, setPending] = useState<string[]>([]);
  const [taken, setTaken] = useState<string[]>([]);
  const [feedback, setFeedback] = useState<Feedback>(null);
  const [kind, setKind] = useState<(typeof UNIT_KINDS)[number]>("board");
  const [state, setState] = useState<(typeof INTAKE_STATES)[number]>(defaultState);
  const [hwRevision, setHwRevision] = useState("");
  const [typed, setTyped] = useState("");
  const [camera, setCamera] = useState(false);
  const [busy, setBusy] = useState(false);

  useEffect(() => primeScanAudio(), []);

  const available = data?.summary.available ?? 0;
  const labelled = useMemo(
    () => new Set((data?.units ?? []).map(u => u.code).filter((c): c is string => !!c)),
    [data],
  );

  const fail = useCallback((text: string) => {
    playScanSound("error");
    setFeedback({ tone: "error", text });
  }, []);

  const onScan = useCallback(
    (raw: string) => {
      const code = codeFromScan(raw);
      if (!code) return fail("Not a unit label.");
      if (pending.includes(code)) return fail(`${code} is already scanned.`);
      if (labelled.has(code)) return fail(`${code} is already a unit of this lot.`);
      if (pending.length >= available) {
        return fail(`All ${available} un-labelled pieces of this lot are scanned.`);
      }
      playScanSound("success");
      setPending(prev => [...prev, code]);
      setFeedback({ tone: "ok", text: `${code} added.` });
    },
    [pending, available, labelled, fail],
  );

  useKeyboardWedge(onScan, open);
  const onCamera = useCallback((s: ScanResult) => onScan(s.data), [onScan]);

  function submitTyped(e: React.FormEvent) {
    e.preventDefault();
    if (!typed.trim()) return;
    onScan(typed);
    setTyped("");
  }

  function close() {
    setPending([]);
    setTaken([]);
    setFeedback(null);
    onClose();
  }

  async function finish() {
    if (!pending.length) return;
    setBusy(true);
    try {
      const out = await api.post<IntakeResponse>(`/lots/${lotId}/units`, {
        codes: pending,
        kind,
        state,
        hw_revision: hwRevision.trim() || undefined,
      });
      qc.invalidateQueries({ queryKey: wsKeyOf(workspaceId, "lot", lotId) });
      qc.invalidateQueries({ queryKey: wsKeyOf(workspaceId, "units") });
      toast.success(`Labelled ${out.created.length} unit${out.created.length === 1 ? "" : "s"}.`);
      close();
    } catch (e) {
      const body = errorBody(e);
      if (Array.isArray(body.taken)) {
        setTaken(body.taken as string[]);
        fail("Some codes are already used elsewhere — remove them and finish again.");
      } else if (Array.isArray(body.unknown)) {
        // Labels are assigned from pre-printed blank stickers of this workspace.
        setTaken(body.unknown as string[]);
        fail("Some codes are not blank stickers printed for this workspace — remove them and finish again.");
      } else if (body.code === "unit.intake_exceeds_lot") {
        fail(`The lot has only ${String(body.available)} un-labelled pieces left.`);
      } else {
        fail(e instanceof ApiError ? e.userMessage : "Labelling failed.");
      }
    } finally {
      setBusy(false);
    }
  }

  return (
    <Modal open={open} onClose={close} title="Label boards" size="sm">
      <div className="space-y-3 text-sm">
        <div className="flex items-center justify-between gap-2">
          <div data-testid="label-count" className="tabular-nums">
            <span className="text-lg font-semibold">{pending.length}</span>
            <span className="text-muted"> / {available} to label</span>
            {data && data.summary.units_total > 0 && (
              <span className="text-muted"> · {data.summary.units_total} already units</span>
            )}
          </div>
          <button
            type="button"
            className="btn btn-sm inline-flex items-center gap-1"
            onClick={() => setCamera(c => !c)}
          >
            {camera ? <CameraOff size={14} /> : <Camera size={14} />}
            {camera ? "Camera off" : "Camera on"}
          </button>
        </div>
        <div className="text-xs text-muted inline-flex items-center gap-1.5">
          <Keyboard size={14} /> USB / Bluetooth reader ready — scan one sticker after another.
        </div>
        {camera && <Scanner onScan={onCamera} symbologies={SYMBOLOGIES} className="flex flex-col h-[35vh]" />}
        <form className="flex gap-2" onSubmit={submitTyped}>
          <label className="sr-only" htmlFor="label-boards-code">Label code</label>
          <input
            id="label-boards-code"
            className="input min-w-0 flex-1 font-mono"
            placeholder="Type or paste a label code"
            value={typed}
            onChange={e => setTyped(e.target.value)}
          />
          <button type="submit" className="btn btn-sm" disabled={!typed.trim()}>Add</button>
        </form>
        {feedback && (
          <div role="status" className={feedback.tone === "ok" ? "text-accent" : "text-danger"}>
            {feedback.text}
          </div>
        )}
        {pending.length > 0 && (
          <ul className="flex flex-wrap gap-1.5" aria-label="Scanned codes">
            {pending.map(code => (
              <li key={code} className={`pill font-mono inline-flex items-center gap-1 ${taken.includes(code) ? "bg-danger/20 text-danger" : ""}`}>
                {code}
                <button
                  type="button"
                  aria-label={`Remove ${code}`}
                  onClick={() => {
                    setPending(prev => prev.filter(c => c !== code));
                    setTaken(prev => prev.filter(c => c !== code));
                  }}
                >
                  <X size={12} />
                </button>
              </li>
            ))}
          </ul>
        )}
        <div className="grid grid-cols-3 gap-2">
          <div>
            <label className="label" htmlFor="label-boards-kind">Kind</label>
            <select id="label-boards-kind" className="input" value={kind} onChange={e => setKind(e.target.value as typeof kind)}>
              {UNIT_KINDS.map(k => <option key={k} value={k}>{k}</option>)}
            </select>
          </div>
          <div>
            <label className="label" htmlFor="label-boards-state">State</label>
            <select id="label-boards-state" className="input" value={state} onChange={e => setState(e.target.value as typeof state)}>
              {INTAKE_STATES.map(s => <option key={s} value={s}>{s}</option>)}
            </select>
          </div>
          <div>
            <label className="label" htmlFor="label-boards-rev">HW revision</label>
            <input id="label-boards-rev" className="input" value={hwRevision} onChange={e => setHwRevision(e.target.value)} />
          </div>
        </div>
        <div className="flex justify-end gap-2">
          <button type="button" className="btn" onClick={close}>Cancel</button>
          <button type="button" className="btn-primary" disabled={!pending.length || busy} onClick={() => void finish()}>
            {busy ? "Labelling…" : `Finish (${pending.length})`}
          </button>
        </div>
      </div>
    </Modal>
  );
}
