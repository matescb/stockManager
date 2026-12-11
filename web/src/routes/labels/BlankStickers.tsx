/**
 * `/settings/blank-stickers` — pre-printed blank stickers.
 *
 * Stickers are printed BEFORE anything owns them: each carries a fresh code
 * and is bound to a bag (or, later, a board) by scanning it. This page:
 *  - prints a new batch on the bag roll (25x25, QR of the scan URL) or the
 *    board roll (10x5, six across, DataMatrix of the bare code);
 *  - lists batches with how many were printed and assigned, and re-prints;
 *  - records which roll is in the printer — rows for the other roll stay
 *    queued as "waiting for media …" until it is switched;
 *  - queues the DataMatrix sample row for a scanner test.
 *
 * Mutations are admin-only server-side; like the label designer, a member
 * sees the page and gets the 403 message on a click.
 */
import { useState } from "react";
import { Link } from "react-router-dom";
import { AlertTriangle, Printer, RotateCcw, ScanLine } from "lucide-react";
import { toast } from "sonner";
import { ApiError } from "@/lib/api";
import { formatDateTime } from "@/lib/format";
import QueryStateBoundary from "@/components/QueryStateBoundary";
import {
  ROLLS,
  heldReason,
  mediaLabel,
  rollForKind,
  rowsFor,
  useBlankBatches,
  useMediaState,
  useMintAndPrint,
  useReprintBatch,
  useSampleSheet,
  useSetLoadedRoll,
  type Batch,
  type Queued,
  type StickerKind,
} from "./stickers";

const MAX_COUNT = 600;

function failed(err: unknown, fallback: string) {
  toast.error(err instanceof ApiError ? err.userMessage : fallback);
}

/** One toast for "rows queued", saying so when they wait for another roll. */
function announceQueued(queued: Queued | null | undefined, what: string) {
  const rows = queued?.rows ?? 0;
  const held = heldReason(queued);
  const rowsText = `${rows} row${rows === 1 ? "" : "s"}`;
  if (held) {
    toast.warning(`${what}: ${rowsText} queued, ${held}. Load that roll and switch "Roll in the printer".`);
  } else {
    toast.success(`${what}: ${rowsText} queued for the printer.`);
  }
}

function RollCard() {
  const media = useMediaState();
  const setRoll = useSetLoadedRoll();
  const loaded = media.data?.loaded?.key ?? "";

  async function onChange(key: string) {
    const roll = ROLLS.find((r) => r.key === key) ?? null;
    try {
      await setRoll.mutateAsync(roll);
      toast.success(roll ? `Printer roll: ${roll.label}.` : "Roll setting cleared — every job prints.");
    } catch (err) {
      failed(err, "Could not change the roll setting.");
    }
  }

  const queue = media.data?.queue ?? [];
  return (
    <section className="card p-4 space-y-3" aria-labelledby="roll-title">
      <h2 id="roll-title" className="card-title">Roll in the printer</h2>
      <p className="text-sm text-muted">
        The printer holds one roll. Jobs for the other roll wait in the queue and
        print once you switch this after changing the roll.
      </p>
      <label className="label" htmlFor="loaded-roll">Loaded roll</label>
      <select
        id="loaded-roll"
        className="input max-w-sm"
        value={loaded}
        disabled={setRoll.isPending || media.isLoading}
        onChange={(e) => void onChange(e.target.value)}
      >
        <option value="">Not set (print everything)</option>
        {ROLLS.map((r) => (
          <option key={r.key} value={r.key}>{r.label}</option>
        ))}
        {loaded && !ROLLS.some((r) => r.key === loaded) && <option value={loaded}>{loaded}</option>}
      </select>
      <div data-testid="print-queue" className="space-y-1 text-sm">
        {queue.length === 0 ? (
          <div className="text-muted">Nothing waiting in the print queue.</div>
        ) : (
          queue.map((q) => (
            <div key={q.media ?? "none"} className="flex items-center gap-2">
              <span className="tabular-nums">{q.queued}</span>
              <span>row{q.queued === 1 ? "" : "s"} for {mediaLabel(q.media)}</span>
              {q.held ? (
                <span className="pill bg-warning/15 text-warning inline-flex items-center gap-1">
                  <AlertTriangle size={12} /> waiting for media {q.media}
                </span>
              ) : (
                <span className="pill">printing next</span>
              )}
            </div>
          ))
        )}
      </div>
    </section>
  );
}

function NewBatchCard() {
  const [kind, setKind] = useState<StickerKind>("bag");
  const [count, setCount] = useState(6);
  const mint = useMintAndPrint();
  const sample = useSampleSheet();
  const valid = Number.isInteger(count) && count >= 1 && count <= MAX_COUNT;

  async function onPrint() {
    try {
      const minted = await mint.mutateAsync({ kind, count });
      announceQueued(minted.print, `${minted.codes.length} blank stickers`);
    } catch (err) {
      failed(err, "Could not print the batch.");
    }
  }

  async function onSample() {
    try {
      announceQueued(await sample.mutateAsync(), "DataMatrix sample row");
    } catch (err) {
      failed(err, "Could not queue the sample row.");
    }
  }

  return (
    <section className="card p-4 space-y-3" aria-labelledby="batch-title">
      <h2 id="batch-title" className="card-title">Print a new batch</h2>
      <fieldset className="space-y-1">
        <legend className="label">Sticker</legend>
        {ROLLS.map((r) => (
          <label key={r.kind} className="flex items-center gap-2 text-sm">
            <input
              type="radio"
              name="sticker-kind"
              value={r.kind}
              checked={kind === r.kind}
              onChange={() => setKind(r.kind)}
            />
            {r.kind === "bag" ? "Bag sticker, 25 x 25 mm (QR)" : "Board label, 10 x 5 mm, 6 across (DataMatrix)"}
          </label>
        ))}
      </fieldset>
      <div>
        <label className="label" htmlFor="sticker-count">How many</label>
        <input
          id="sticker-count"
          type="number"
          min={1}
          max={MAX_COUNT}
          step={1}
          className="input w-32 tabular-nums"
          value={Number.isFinite(count) ? count : ""}
          onChange={(e) => setCount(Math.floor(Number(e.target.value)))}
        />
        <div className="text-xs text-muted mt-1">
          {valid
            ? `${rowsFor(kind, count)} printer row${rowsFor(kind, count) === 1 ? "" : "s"} on the ${rollForKind(kind).label.toLowerCase()} roll`
            : `1 to ${MAX_COUNT} stickers per batch`}
        </div>
      </div>
      <div className="flex flex-wrap gap-2">
        <button
          type="button"
          className="btn-primary inline-flex items-center gap-1"
          disabled={!valid || mint.isPending}
          onClick={() => void onPrint()}
        >
          <Printer size={15} /> {mint.isPending ? "Printing…" : "Print batch"}
        </button>
        <button
          type="button"
          className="btn inline-flex items-center gap-1"
          disabled={sample.isPending}
          title="One row of board labels, each column a different DataMatrix size, to test the hand scanner"
          onClick={() => void onSample()}
        >
          <ScanLine size={15} /> Print DataMatrix sample row
        </button>
      </div>
    </section>
  );
}

function BatchRow({ batch }: { batch: Batch }) {
  const reprint = useReprintBatch();
  const unused = batch.total - batch.assigned;

  async function onReprint(onlyUnassigned: boolean) {
    try {
      const queued = await reprint.mutateAsync({ batchId: batch.batch_id, onlyUnassigned });
      announceQueued(queued, onlyUnassigned ? "Unused stickers" : "Batch");
    } catch (err) {
      failed(err, "Could not re-print the batch.");
    }
  }

  return (
    <tr data-testid="sticker-batch">
      <td>{formatDateTime(batch.created_at)}</td>
      <td>{batch.label_kind === "board" ? "Board 10x5" : batch.label_kind === "bag" ? "Bag 25x25" : batch.label_kind ?? "—"}</td>
      <td className="tabular-nums text-right">{batch.total}</td>
      <td className="tabular-nums text-right">{batch.printed}</td>
      <td className="tabular-nums text-right">{batch.assigned} / {batch.total}</td>
      <td className="text-muted">{batch.last_printed_at ? formatDateTime(batch.last_printed_at) : "never"}</td>
      <td>
        <div className="flex justify-end gap-1">
          <button
            type="button"
            className="btn btn-sm inline-flex items-center gap-1"
            disabled={reprint.isPending}
            onClick={() => void onReprint(false)}
          >
            <RotateCcw size={13} /> Re-print
          </button>
          {batch.assigned > 0 && unused > 0 && (
            <button
              type="button"
              className="btn btn-sm"
              disabled={reprint.isPending}
              onClick={() => void onReprint(true)}
            >
              Re-print {unused} unused
            </button>
          )}
        </div>
      </td>
    </tr>
  );
}

function BatchesCard() {
  const batches = useBlankBatches();
  const rows = batches.data ?? [];
  return (
    <section className="card p-4 space-y-3" aria-labelledby="batches-title">
      <h2 id="batches-title" className="card-title">Batches</h2>
      <QueryStateBoundary query={batches} resourceLabel="sticker batches">
        {rows.length === 0 ? (
          <div className="text-sm text-muted">No sticker batches yet.</div>
        ) : (
          <div className="overflow-x-auto">
            <table className="table w-full text-sm">
              <thead>
                <tr>
                  <th className="text-left">Printed on</th>
                  <th className="text-left">Kind</th>
                  <th className="text-right">Stickers</th>
                  <th className="text-right">Printed</th>
                  <th className="text-right">Assigned</th>
                  <th className="text-left">Last print</th>
                  <th />
                </tr>
              </thead>
              <tbody>
                {rows.map((b) => <BatchRow key={b.batch_id} batch={b} />)}
              </tbody>
            </table>
          </div>
        )}
      </QueryStateBoundary>
    </section>
  );
}

export default function BlankStickersPage() {
  return (
    <div className="space-y-4 max-w-5xl">
      <div>
        <h1 className="page-title mb-1">Blank stickers</h1>
        <p className="text-sm text-muted max-w-3xl">
          Print stickers ahead of time, stick one on a bag that has no
          distributor code, then scan it in box intake (or open its QR) to say
          what is in the bag. Each sticker is assigned once.{" "}
          <Link to="/help/pre-printed-stickers" className="text-accent hover:underline">How it works</Link>
          {" · "}
          <Link to="/settings/label-templates" className="text-accent hover:underline">Label templates</Link>
        </p>
      </div>
      <div className="grid gap-4 lg:grid-cols-2">
        <NewBatchCard />
        <RollCard />
      </div>
      <BatchesCard />
    </div>
  );
}
