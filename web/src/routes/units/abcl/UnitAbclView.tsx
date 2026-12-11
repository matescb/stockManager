/**
 * As-built configuration list (ABCL) page for one unit.
 *
 * Mounted at `/units/:unitId/abcl`. Shows the live tree (or a frozen
 * snapshot), prints like the build pick list, downloads CSV / JSON, takes
 * a snapshot with a reason, and diffs two versions (or a version against
 * live). Everything is read through `lib/api.ts`; the server builds the
 * documents (`backend/app/domain/units/abcl.py`).
 */
import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useParams } from "react-router-dom";
import { api, ApiError } from "@/lib/api";
import { useWsKey } from "@/lib/queryKeys";
import { formatDateTime } from "@/lib/format";
import AbclDiff from "./AbclDiff";
import AbclSheet from "./AbclSheet";
import { ABCL_NO_PRINT_CLASS } from "./printStyles";
import type { Abcl, AbclDiffResult, AbclRef, AbclSnapshot, AbclSnapshotSummary } from "./types";

export default function UnitAbclView() {
  const { unitId } = useParams<{ unitId: string }>();
  if (!unitId) return <div className="text-danger text-sm p-4">Missing unit id.</div>;
  return <UnitAbcl key={unitId} unitId={unitId} />;
}

function refParam(ref: AbclRef): string {
  return ref === "live" ? "live" : String(ref);
}

function errorText(error: unknown): string {
  return error instanceof ApiError ? error.userMessage : "";
}

function UnitAbcl({ unitId }: { unitId: string }) {
  const [viewing, setViewing] = useState<AbclRef>("live");
  const [diffPair, setDiffPair] = useState<{ from: AbclRef; to: AbclRef } | null>(null);
  const qc = useQueryClient();
  const abclKey = useWsKey("unit", unitId, "abcl");
  const snapshotsKey = useWsKey("unit", unitId, "abcl", "snapshots");
  const snapshotKey = useWsKey("unit", unitId, "abcl", "snapshot", viewing);
  const diffKey = useWsKey("unit", unitId, "abcl", "diff", diffPair?.from, diffPair?.to);

  const live = useQuery({
    queryKey: abclKey,
    queryFn: ({ signal }) => api.get<Abcl>(`/units/${unitId}/abcl`, { signal }),
    enabled: viewing === "live",
  });
  const snapshots = useQuery({
    queryKey: snapshotsKey,
    queryFn: ({ signal }) =>
      api.get<AbclSnapshotSummary[]>(`/units/${unitId}/abcl/snapshots`, { signal }),
  });
  const snapshot = useQuery({
    queryKey: snapshotKey,
    queryFn: ({ signal }) =>
      api.get<AbclSnapshot>(`/units/${unitId}/abcl/snapshots/${viewing}`, { signal }),
    enabled: viewing !== "live",
  });
  const diff = useQuery({
    queryKey: diffKey,
    queryFn: ({ signal }) =>
      api.get<AbclDiffResult>(
        `/units/${unitId}/abcl/diff?from=${refParam(diffPair!.from)}&to=${refParam(diffPair!.to)}`,
        { signal },
      ),
    enabled: diffPair !== null,
  });

  const take = useMutation({
    mutationFn: (reason: string) =>
      api.post<AbclSnapshot>(`/units/${unitId}/abcl/snapshots`, { reason: reason || null }),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: snapshotsKey });
    },
  });

  const query = viewing === "live" ? live : snapshot;
  const document: Abcl | undefined =
    viewing === "live" ? live.data : snapshot.data?.content;

  const downloadBase =
    viewing === "live"
      ? `/api/units/${unitId}/abcl`
      : `/api/units/${unitId}/abcl/snapshots/${viewing}`;

  return (
    <div className="p-4 space-y-4">
      {query.isError && (
        <div className="text-danger text-sm">
          Failed to load the configuration list. {errorText(query.error)}
        </div>
      )}
      {!document && !query.isError && <div className="text-muted">Loading…</div>}
      {document && (
        <AbclSheet
          data={document}
          title={viewing === "live" ? undefined : `Snapshot v${viewing}`}
          controls={
            <div className="flex flex-wrap gap-2 mb-3 items-center">
              <button type="button" className="btn" onClick={() => window.print()}>
                Print
              </button>
              <a className="btn" href={`${downloadBase}?format=csv`} download>
                CSV
              </a>
              <a className="btn" href={`${downloadBase}?format=json`} download>
                JSON
              </a>
              {viewing !== "live" && (
                <button type="button" className="btn" onClick={() => setViewing("live")}>
                  Back to live
                </button>
              )}
            </div>
          }
        />
      )}

      <div className={ABCL_NO_PRINT_CLASS}>
        <SnapshotPanel
          snapshots={snapshots.data ?? []}
          viewing={viewing}
          onView={setViewing}
          onDiff={(from, to) => setDiffPair({ from, to })}
          onTake={(reason) => take.mutate(reason)}
          taking={take.isPending}
          takeError={take.isError ? errorText(take.error) || "Snapshot failed." : null}
        />
        {diffPair && diff.data && <AbclDiff diff={diff.data} />}
        {diffPair && diff.isError && (
          <div className="text-danger text-sm">Diff failed. {errorText(diff.error)}</div>
        )}
      </div>
    </div>
  );
}

function SnapshotPanel({
  snapshots,
  viewing,
  onView,
  onDiff,
  onTake,
  taking,
  takeError,
}: {
  snapshots: AbclSnapshotSummary[];
  viewing: AbclRef;
  onView: (ref: AbclRef) => void;
  onDiff: (from: AbclRef, to: AbclRef) => void;
  onTake: (reason: string) => void;
  taking: boolean;
  takeError: string | null;
}) {
  const [reason, setReason] = useState("");
  return (
    <div className="card mb-4">
      <h2 className="card-title">Snapshots</h2>
      <p className="text-xs text-muted mb-2">
        A snapshot freezes this list as it is now — take one when the device ships.
      </p>
      <form
        className="flex gap-2 mb-3"
        onSubmit={(e) => {
          e.preventDefault();
          onTake(reason.trim());
          setReason("");
        }}
      >
        <input
          className="input flex-1"
          aria-label="Snapshot reason"
          placeholder="Reason (e.g. shipped to customer)"
          maxLength={500}
          value={reason}
          onChange={(e) => setReason(e.target.value)}
        />
        <button type="submit" className="btn btn-primary" disabled={taking}>
          Take snapshot
        </button>
      </form>
      {takeError && <div className="text-danger text-sm mb-2">{takeError}</div>}
      {snapshots.length === 0 ? (
        <p className="text-sm text-muted">No snapshots yet.</p>
      ) : (
        <table className="table">
          <thead>
            <tr>
              <th>Version</th>
              <th>Taken</th>
              <th>Reason</th>
              <th>Items</th>
              <th />
            </tr>
          </thead>
          <tbody>
            {snapshots.map((s, i) => {
              const previous = snapshots[i + 1];
              return (
                <tr key={s.id} className={viewing === s.version ? "font-medium" : undefined}>
                  <td>v{s.version}</td>
                  <td>{formatDateTime(s.created_at)}</td>
                  <td>{s.reason ?? ""}</td>
                  <td>{s.item_count}</td>
                  <td className="flex gap-1">
                    <button type="button" className="btn" onClick={() => onView(s.version)}>
                      View
                    </button>
                    <button
                      type="button"
                      className="btn"
                      onClick={() => onDiff(s.version, "live")}
                    >
                      Diff vs live
                    </button>
                    {previous && (
                      <button
                        type="button"
                        className="btn"
                        onClick={() => onDiff(previous.version, s.version)}
                      >
                        Diff vs v{previous.version}
                      </button>
                    )}
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      )}
    </div>
  );
}
