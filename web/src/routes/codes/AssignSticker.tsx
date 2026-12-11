/**
 * "Assign this sticker" — what `/c/:code` shows for a pre-printed blank
 * sticker that names nothing yet.
 *
 * A bag sticker starts the bag flow: pick (or scan, or type) the part, the
 * count and the box, and the server's box intake makes ONE lot in that box
 * bound to this code (`POST /api/storage/{id}/intake` with `code`). An MPN
 * that is not in the library is created from the parts provider, exactly as
 * in box intake. A board sticker waits for the units feature.
 */
import { useEffect, useMemo, useState } from "react";
import type React from "react";
import { useNavigate } from "react-router-dom";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Camera, CameraOff, Tag } from "lucide-react";
import { toast } from "sonner";
import Scanner, { type ScanResult } from "@/components/scanner/Scanner";
import { api, ApiError } from "@/lib/api";
import { parseBagCode } from "@/lib/bagCode";
import { useWsKey } from "@/lib/queryKeys";
import type { Part, StorageLocation } from "@/types";

const LAST_BOX_PREF = "assignSticker:box";
const SEARCH_DEBOUNCE_MS = 250;

export type BlankCode = {
  code: string;
  label_kind?: string | null;
  batch_id?: string | null;
};

type IntakeResult = { lot_id: string; part: { id: string; name: string } };

function readLastBox(): string {
  try {
    return localStorage.getItem(LAST_BOX_PREF) ?? "";
  } catch {
    return "";
  }
}

function rememberBox(id: string) {
  try {
    localStorage.setItem(LAST_BOX_PREF, id);
  } catch {
    /* private mode: not remembered */
  }
}

function useDebounced(value: string, ms: number): string {
  const [debounced, setDebounced] = useState(value);
  useEffect(() => {
    const t = setTimeout(() => setDebounced(value), ms);
    return () => clearTimeout(t);
  }, [value, ms]);
  return debounced;
}

function Header({ code }: { code: string }) {
  return (
    <div className="flex items-start gap-3">
      <Tag size={18} className="text-accent shrink-0 mt-0.5" />
      <div>
        <h1 className="page-title">Assign this sticker</h1>
        <p className="text-sm text-muted mt-1">
          Sticker <span className="font-mono">{code}</span> is blank — nothing is
          recorded for it yet.
        </p>
      </div>
    </div>
  );
}

function BoardSticker({ code }: { code: string }) {
  return (
    <div className="card p-6 max-w-xl space-y-3">
      <Header code={code} />
      <p className="text-sm">
        This is a board label. Board tracking arrives with the units feature;
        until then the sticker stays unassigned and nothing needs doing.
      </p>
    </div>
  );
}

function BagSticker({ code }: { code: string }) {
  const navigate = useNavigate();
  const qc = useQueryClient();
  const codeKey = useWsKey("code", code);
  const [search, setSearch] = useState("");
  const [part, setPart] = useState<Pick<Part, "id" | "name" | "mpn"> | null>(null);
  const [quantity, setQuantity] = useState("");
  const [boxId, setBoxId] = useState(readLastBox);
  const [camera, setCamera] = useState(false);
  const [saving, setSaving] = useState(false);
  const term = useDebounced(search.trim(), SEARCH_DEBOUNCE_MS);

  const storage = useQuery({
    queryKey: useWsKey("storage"),
    queryFn: ({ signal }) => api.get<StorageLocation[]>("/storage", { signal }),
  });
  const boxes = useMemo(
    () => (storage.data ?? []).filter((s) => !s.archived_at),
    [storage.data],
  );
  const parts = useQuery({
    queryKey: useWsKey("parts", "sticker-picker", term),
    enabled: term.length > 0 && part === null,
    queryFn: ({ signal }) => {
      const params = new URLSearchParams({ limit: "8", q: term, search: term });
      return api.get<Part[]>(`/parts?${params.toString()}`, { signal });
    },
  });

  const qty = Number(quantity);
  const qtyOk = Number.isInteger(qty) && qty > 0;
  const box = boxes.find((b) => b.id === boxId);
  const mpn = search.trim();
  const ready = qtyOk && !!box && (part !== null || mpn.length > 0);

  function onScan(s: ScanResult) {
    const scanned = parseBagCode(s.data).mpn.trim() || s.data.trim();
    setPart(null);
    setSearch(scanned);
    setCamera(false);
  }

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    if (!ready || !box) return;
    setSaving(true);
    try {
      const res = await api.post<IntakeResult>(`/storage/${box.id}/intake`, {
        code,
        quantity: qty,
        ...(part ? { part_id: part.id } : { mpn }),
        // Assign only: a sticker someone bound meanwhile is a 409, never a
        // found bag moved into this box and recounted.
        expect_blank: true,
      });
      rememberBox(box.id);
      toast.success(`Sticker ${code} is now the bag of ${res.part.name} in ${box.name}.`);
      await qc.invalidateQueries({ queryKey: codeKey });
      navigate(`/lots/${res.lot_id}/info`, { replace: true });
    } catch (err) {
      toast.error(err instanceof ApiError ? err.userMessage : "Could not assign the sticker.");
      if (err instanceof ApiError && err.code === "code.already_assigned") {
        void qc.invalidateQueries({ queryKey: codeKey });
      }
    } finally {
      setSaving(false);
    }
  }

  const matches = parts.data ?? [];
  return (
    <form className="card p-6 max-w-xl space-y-4" onSubmit={submit} aria-label="Assign bag sticker">
      <Header code={code} />
      <p className="text-sm text-muted">
        A bag sticker identifies one bag. Say what is in it, how many, and which
        box it goes in.
      </p>

      <div className="space-y-1">
        <div className="flex items-center justify-between">
          <label className="label" htmlFor="sticker-part">Part (MPN or name)</label>
          <button
            type="button"
            className="btn btn-sm inline-flex items-center gap-1"
            onClick={() => setCamera((v) => !v)}
          >
            {camera ? <CameraOff size={14} /> : <Camera size={14} />}
            {camera ? "Close camera" : "Scan part"}
          </button>
        </div>
        {camera && (
          <Scanner
            onScan={onScan}
            symbologies={["DataMatrix", "QR", "Code128", "Code39"]}
            className="flex flex-col h-[30vh]"
          />
        )}
        {part ? (
          <div className="flex items-center gap-2 text-sm" data-testid="sticker-part-picked">
            <span className="font-medium">{part.name}</span>
            {part.mpn && <span className="text-muted font-mono">{part.mpn}</span>}
            <button type="button" className="btn btn-sm" onClick={() => setPart(null)}>Change</button>
          </div>
        ) : (
          <>
            <input
              id="sticker-part"
              className="input w-full"
              autoComplete="off"
              placeholder="Type or scan the MPN"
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
            {mpn && matches.length === 0 && !parts.isFetching && (
              <div className="text-xs text-muted">
                Not in the library — saving looks <span className="font-mono">{mpn}</span> up
                at the parts provider and creates it.
              </div>
            )}
          </>
        )}
      </div>

      <div className="flex flex-wrap gap-4">
        <div>
          <label className="label" htmlFor="sticker-qty">Quantity in the bag</label>
          <input
            id="sticker-qty"
            type="number"
            min={1}
            step={1}
            className="input w-32 tabular-nums"
            value={quantity}
            onChange={(e) => setQuantity(e.target.value)}
          />
        </div>
        <div className="min-w-[12rem] flex-1">
          <label className="label" htmlFor="sticker-box">Box</label>
          <select
            id="sticker-box"
            className="input w-full"
            value={box ? box.id : ""}
            onChange={(e) => setBoxId(e.target.value)}
          >
            <option value="">Choose a storage location…</option>
            {boxes.map((b) => (
              <option key={b.id} value={b.id}>{b.name}</option>
            ))}
          </select>
        </div>
      </div>

      <button type="submit" className="btn-primary" disabled={!ready || saving}>
        {saving ? "Saving…" : "Assign sticker to this bag"}
      </button>
    </form>
  );
}

/** The blank-sticker view of `/c/:code`. */
export default function AssignSticker({ blank }: { blank: BlankCode }) {
  if (blank.label_kind === "board") return <BoardSticker code={blank.code} />;
  return <BagSticker code={blank.code} />;
}
