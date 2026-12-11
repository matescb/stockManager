/**
 * "This is a new board" — the unit view of a blank sticker on `/c/:code`.
 *
 * Picking a LOT labels one piece of it (`POST /api/lots/{lot}/units`, the
 * same intake the lot's "Label boards" dialog uses: provenance from the
 * lot, its bin, the lot capacity cap, and no ledger row). Picking only a
 * PART makes a unit that never touches the ledger (`POST /api/units`). In
 * both cases the server ASSIGNS this blank sticker to the new unit; the
 * page then opens the unit.
 */
import { useMemo, useState } from "react";
import type React from "react";
import { useNavigate } from "react-router-dom";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";
import { api, ApiError } from "@/lib/api";
import { useWsKey } from "@/lib/queryKeys";
import type { Part } from "@/types";
import { SEARCH_DEBOUNCE_MS, StickerHeader, useDebounced } from "./stickerShared";

const UNIT_KINDS = ["board", "device", "module", "sim", "other"] as const;
const START_STATES = ["received", "assembled"] as const;

type PartLot = { id: string; name: string | null; serial_number: string | null; created_at: string };
type UnitRef = { id: string };
type IntakeOut = { created: UnitRef[]; existing: UnitRef[] };

function lotLabel(lot: PartLot): string {
  const when = lot.created_at.slice(0, 10);
  const name = lot.name || "Lot";
  return lot.serial_number ? `${name} · SN ${lot.serial_number} · ${when}` : `${name} · ${when}`;
}

export default function UnitSticker({ code }: { code: string }) {
  const navigate = useNavigate();
  const qc = useQueryClient();
  const codeKey = useWsKey("code", code);
  const [search, setSearch] = useState("");
  const [part, setPart] = useState<Pick<Part, "id" | "name" | "mpn"> | null>(null);
  const [lotId, setLotId] = useState<string | null>(null);
  const [kind, setKind] = useState<(typeof UNIT_KINDS)[number]>("board");
  const [state, setState] = useState<(typeof START_STATES)[number]>("received");
  const [saving, setSaving] = useState(false);
  const term = useDebounced(search.trim(), SEARCH_DEBOUNCE_MS);

  const parts = useQuery({
    queryKey: useWsKey("parts", "unit-sticker-picker", term),
    enabled: term.length > 0 && part === null,
    queryFn: ({ signal }) => {
      const params = new URLSearchParams({ limit: "8", q: term, search: term });
      return api.get<Part[]>(`/parts?${params.toString()}`, { signal });
    },
  });
  const lots = useQuery({
    queryKey: useWsKey("part", part?.id, "lots"),
    enabled: part !== null,
    queryFn: ({ signal }) => api.get<PartLot[]>(`/parts/${part!.id}/lots`, { signal }),
  });
  const lotList = useMemo(() => lots.data ?? [], [lots.data]);
  // One lot → it is almost certainly the one; several → the user picks.
  const chosenLot = lotId ?? (lotList.length === 1 ? lotList[0].id : "");

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    if (!part) return;
    setSaving(true);
    try {
      let unitId: string;
      if (chosenLot) {
        const out = await api.post<IntakeOut>(`/lots/${chosenLot}/units`, {
          codes: [code],
          kind,
          state,
        });
        unitId = (out.created[0] ?? out.existing[0]).id;
      } else {
        const out = await api.post<UnitRef>("/units", {
          part_id: part.id,
          kind,
          state,
          code,
          idempotency_key: `sticker-${code}`,
        });
        unitId = out.id;
      }
      toast.success(`Sticker ${code} now labels a ${kind} of ${part.name}.`);
      await qc.invalidateQueries({ queryKey: codeKey });
      navigate(`/units/${unitId}/overview`, { replace: true });
    } catch (err) {
      toast.error(err instanceof ApiError ? err.userMessage : "Could not assign the sticker.");
    } finally {
      setSaving(false);
    }
  }

  const matches = parts.data ?? [];
  return (
    <form className="card p-6 max-w-xl space-y-4" onSubmit={submit} aria-label="Assign unit sticker">
      <StickerHeader code={code} />
      <p className="text-sm text-muted">
        A board label names one board, device, module or SIM. Pick what it is;
        pick the lot it came from so the lot&apos;s stock follows the board when it
        leaves storage.
      </p>

      <div className="space-y-1">
        <label className="label" htmlFor="unit-sticker-part">Part</label>
        {part ? (
          <div className="flex items-center gap-2 text-sm" data-testid="unit-sticker-part-picked">
            <span className="font-medium">{part.name}</span>
            {part.mpn && <span className="text-muted font-mono">{part.mpn}</span>}
            <button
              type="button"
              className="btn btn-sm"
              onClick={() => {
                setPart(null);
                setLotId(null);
              }}
            >
              Change
            </button>
          </div>
        ) : (
          <>
            <input
              id="unit-sticker-part"
              className="input w-full"
              autoComplete="off"
              placeholder="Type the board's name or MPN"
              value={search}
              onChange={(e) => setSearch(e.target.value)}
            />
            {matches.length > 0 && (
              <ul className="border border-border rounded divide-y divide-border text-sm" aria-label="Matching parts">
                {matches.map((p) => (
                  <li key={p.id}>
                    <button
                      type="button"
                      className="w-full text-left px-2 py-1.5 hover:bg-surface-2"
                      onClick={() => setPart({ id: p.id, name: p.name, mpn: p.mpn ?? null })}
                    >
                      <span className="font-medium">{p.name}</span>
                      {p.mpn && <span className="text-muted font-mono ml-2">{p.mpn}</span>}
                    </button>
                  </li>
                ))}
              </ul>
            )}
          </>
        )}
      </div>

      {part && (
        <div>
          <label className="label" htmlFor="unit-sticker-lot">From lot</label>
          <select
            id="unit-sticker-lot"
            className="input w-full"
            value={chosenLot}
            onChange={(e) => setLotId(e.target.value)}
          >
            <option value="">Not from stock (no lot)</option>
            {lotList.map((lot) => (
              <option key={lot.id} value={lot.id}>{lotLabel(lot)}</option>
            ))}
          </select>
        </div>
      )}

      <div className="flex flex-wrap gap-4">
        <div>
          <label className="label" htmlFor="unit-sticker-kind">Kind</label>
          <select
            id="unit-sticker-kind"
            className="input"
            value={kind}
            onChange={(e) => setKind(e.target.value as (typeof UNIT_KINDS)[number])}
          >
            {UNIT_KINDS.map((k) => <option key={k} value={k}>{k}</option>)}
          </select>
        </div>
        <div>
          <label className="label" htmlFor="unit-sticker-state">State</label>
          <select
            id="unit-sticker-state"
            className="input"
            value={state}
            onChange={(e) => setState(e.target.value as (typeof START_STATES)[number])}
          >
            {START_STATES.map((s) => <option key={s} value={s}>{s}</option>)}
          </select>
        </div>
      </div>

      <button type="submit" className="btn-primary" disabled={!part || saving}>
        {saving ? "Saving…" : "This is a new board"}
      </button>
    </form>
  );
}
