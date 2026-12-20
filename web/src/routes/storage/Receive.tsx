/**
 * Receive: the way into box intake with a hand scanner and no hands on the
 * keyboard. Scan a box's label and its intake page opens; bags scanned
 * before the box wait here and go into the box that is scanned next.
 *
 * Nothing is written from this page. What a scan names is asked of the
 * server (`lib/scan/resolve.ts`); the bags themselves are read and saved by
 * the intake page, the same way as when they are scanned there.
 */
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { PackageOpen, X } from "lucide-react";
import { toast } from "sonner";
import { playScanSound, primeScanAudio } from "@/components/scanner/scanSounds";
import { api, ApiError } from "@/lib/api";
import { useWsKey, wsKeyOf } from "@/lib/queryKeys";
import { useAuth } from "@/lib/auth";
import { noteScanResult, printableScan } from "@/lib/scan/history";
import { scanBarrierRaised } from "@/lib/scan/hub";
import { resolveScan, type ScanTarget } from "@/lib/scan/resolve";
import { useScanHandler } from "@/lib/scan/useScanHandler";
import type { StorageLocation } from "@/types";
import { heldKey, loadHeld, MAX_HELD, saveHeld, type HeldScan, type HeldScansState } from "./boxScan/heldScans";

/** Time for the intake page to mount before the next scan is delivered.
 *  Enough only because the box is loaded BEFORE the navigation: the storage
 *  layout renders nothing but "Loading…" until it has the box, and a bag
 *  scanned in that gap would go to the default action and open its lot. */
const PAGE_SETTLE_MS = 300;
const MAX_BOX_MATCHES = 12;
/** A box read this recently is not fetched again before its page opens. */
const BOX_FRESH_MS = 30_000;
/** Object types a sticker may name and still be a bag (or a part to add). */
const BAG_TYPES = new Set(["lot", "part"]);

type Verdict = { box: { id: string; name: string } } | { hold: HeldScan } | { refuse: string };

/** What a scan means on this page. */
function judge(raw: string, target: ScanTarget): Verdict {
  if (target.kind === "blank_code") {
    return { hold: { kind: "sticker", code: target.code, label: target.label } };
  }
  if (target.kind === "unknown") {
    // A distributor label for a part the library does not have yet: intake
    // creates the part, so the bag can wait like any other.
    const mpn = target.bag?.mpn.trim();
    if (mpn || target.bag?.noMpn) {
      return { hold: { kind: "label", raw, label: mpn || "Bag label without a part number" } };
    }
    return { refuse: "Not a box label, and not a bag this workspace knows — scan the box first" };
  }
  if (target.kind !== "object") return { hold: { kind: "label", raw, label: target.label } };
  if (target.entityType === "storage_location") return { box: { id: target.entityId, name: target.label } };
  if (BAG_TYPES.has(target.entityType) && target.code) {
    return { hold: { kind: "sticker", code: target.code, label: target.label } };
  }
  return { refuse: `${target.label} is not a box or a bag` };
}

export default function Receive() {
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const { workspaceId } = useAuth();
  const [held, setHeld] = useState<HeldScan[]>(loadHeld);
  const heldRef = useRef(held);
  heldRef.current = held;
  const [filter, setFilter] = useState("");
  const unmounted = useRef<AbortController | null>(null);

  useEffect(() => saveHeld(held), [held]);

  // Browsers only let audio start after a user gesture.
  useEffect(() => primeScanAudio(), []);
  useEffect(() => {
    const controller = new AbortController();
    unmounted.current = controller;
    return () => controller.abort();
  }, []);

  const boxesQuery = useQuery({
    queryKey: useWsKey("storage"),
    queryFn: ({ signal }) => api.get<StorageLocation[]>("/storage", { signal }),
  });
  const matches = useMemo(() => {
    const needle = filter.trim().toLowerCase();
    const boxes = boxesQuery.data ?? [];
    return (needle ? boxes.filter(b => b.name.toLowerCase().includes(needle)) : boxes).slice(0, MAX_BOX_MATCHES);
  }, [boxesQuery.data, filter]);

  const linkState: HeldScansState | undefined = held.length ? { heldScans: held } : undefined;

  const onScan = useCallback(
    async (raw: string) => {
      const signal = unmounted.current?.signal;
      try {
        const target = await resolveScan(raw, { signal });
        if (signal?.aborted) return;
        // A dialog opened while the lookup ran keeps the page under it.
        if (scanBarrierRaised()) {
          playScanSound("error");
          noteScanResult(raw, { label: "Blocked by a dialog", ok: false });
          toast.error("Close the dialog first");
          return;
        }
        const verdict = judge(raw, target);
        if ("refuse" in verdict) {
          playScanSound("error");
          noteScanResult(raw, { label: "Not a box or a bag", ok: false });
          toast.error(verdict.refuse, { description: printableScan(raw) });
          return;
        }
        if ("box" in verdict) {
          const path = `/storage/${verdict.box.id}/intake`;
          const boxId = verdict.box.id;
          // The hub holds the next scan until this handler returns, so the
          // box is fetched here, into the cache the storage layout reads.
          // A box that cannot be opened keeps the waiting bags on this page.
          const box = await queryClient.fetchQuery({
            queryKey: wsKeyOf(workspaceId, "storage", boxId),
            queryFn: ({ signal: querySignal }) =>
              api.get<StorageLocation>(`/storage/${boxId}`, { signal: querySignal }),
            staleTime: BOX_FRESH_MS,
          });
          if (signal?.aborted) return;
          if (box.archived_at) {
            playScanSound("error");
            noteScanResult(raw, { label: `${verdict.box.name} is archived`, ok: false });
            toast.error(`${verdict.box.name} is archived — nothing can be received into it`);
            return;
          }
          playScanSound("success");
          noteScanResult(raw, { label: `Receive into ${verdict.box.name}`, path, ok: true });
          const waiting = heldRef.current;
          navigate(path, { state: waiting.length ? ({ heldScans: waiting } satisfies HeldScansState) : undefined });
          // Theirs now: the intake page adds them, this list starts empty.
          saveHeld([]);
          await new Promise(resolve => setTimeout(resolve, PAGE_SETTLE_MS));
          return;
        }
        const key = heldKey(verdict.hold);
        if (heldRef.current.some(h => heldKey(h) === key)) {
          playScanSound("needs_info");
          toast.info("That bag is already waiting — now scan the box");
          return;
        }
        if (heldRef.current.length >= MAX_HELD) {
          playScanSound("error");
          toast.error(`${MAX_HELD} bags are waiting — scan the box before any more`);
          return;
        }
        playScanSound("success");
        noteScanResult(raw, { label: `Waiting for a box: ${verdict.hold.label}`, ok: true });
        // Kept in the ref too: the box may be scanned before React renders.
        heldRef.current = [...heldRef.current, verdict.hold];
        setHeld(heldRef.current);
      } catch (err) {
        if (signal?.aborted) return;
        playScanSound("error");
        noteScanResult(raw, { label: "Lookup failed", ok: false });
        toast.error(err instanceof ApiError ? err.userMessage : "Could not look up that scan");
      }
    },
    [navigate, queryClient, workspaceId],
  );
  useScanHandler(onScan, { layer: "page" });

  function release(item: HeldScan) {
    const key = heldKey(item);
    setHeld(list => list.filter(h => heldKey(h) !== key));
  }

  return (
    <div className="max-w-3xl space-y-4">
      <div className="card p-4 flex items-start gap-3">
        <PackageOpen size={28} className="text-accent shrink-0 mt-0.5" aria-hidden="true" />
        <div>
          <h1 className="card-title">Scan the box the bags go into</h1>
          <p className="text-sm text-muted mt-1">
            Its intake page opens and every bag scanned after it is stored there. Bags scanned before a box
            wait below. Scanning another box label on the intake page moves on to that box.
          </p>
        </div>
      </div>

      {held.length > 0 && (
        <section className="card p-3 space-y-2" aria-label="Bags waiting for a box">
          <div className="flex items-center justify-between gap-2">
            <h2 className="section-title">
              {held.length} {held.length === 1 ? "bag" : "bags"} waiting for a box
            </h2>
            <button type="button" className="btn btn-sm" onClick={() => setHeld([])}>Clear</button>
          </div>
          <ul className="space-y-1">
            {held.map(item => (
              <li key={heldKey(item)} data-testid="held-bag" className="flex items-center justify-between gap-2 text-sm">
                <span className="truncate">{item.label}</span>
                <button
                  type="button"
                  className="btn btn-sm"
                  aria-label={`Remove ${item.label}`}
                  title="Remove from the waiting list"
                  onClick={() => release(item)}
                >
                  <X size={14} />
                </button>
              </li>
            ))}
          </ul>
        </section>
      )}

      <section className="card p-3 space-y-2" aria-label="Choose a box">
        <label className="label" htmlFor="receive-box-filter">Or choose the box</label>
        <input
          id="receive-box-filter"
          data-scan-field=""
          className="input w-full"
          placeholder="Filter boxes by name"
          value={filter}
          onChange={e => setFilter(e.target.value)}
        />
        {boxesQuery.isError && <div className="text-sm text-danger">Could not load the storage locations.</div>}
        {boxesQuery.isSuccess && matches.length === 0 && (
          <div className="text-sm text-muted">No storage location matches.</div>
        )}
        <div className="flex flex-wrap gap-2">
          {matches.map(box => (
            <Link
              key={box.id}
              to={`/storage/${box.id}/intake`}
              state={linkState}
              className="btn btn-sm"
              onClick={() => saveHeld([])}
            >
              {box.name}
            </Link>
          ))}
        </div>
      </section>
    </div>
  );
}
