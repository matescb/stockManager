import { useMemo, useState } from "react";
import { ApiError } from "@/lib/api";
import { formatDateTime } from "@/lib/format";
import { usePlaces, useStorageLocations, useUnitEvents } from "./data";
import { useUnitContext } from "./context";
import { MoveDialog, StateDialog, TextEventDialog } from "./UnitDialogs";
import { EVENT_LABELS, IDENTIFIER_LABELS, type IdentifierKind, type UnitEvent } from "./types";

type Names = { storage: Map<string, string>; places: Map<string, string> };

function str(v: unknown): string | null {
  return typeof v === "string" && v.trim() ? v : null;
}

function destination(p: Record<string, unknown>, names: Names): string {
  const storageId = str(p.storage_location_id);
  const placeId = str(p.place_id);
  if (storageId) return names.storage.get(storageId) ?? "a bin";
  if (placeId) return names.places.get(placeId) ?? "a place";
  return "stock";
}

/** One-line human summary of an event's payload. */
export function eventSummary(e: UnitEvent, names: Names): string {
  const p = e.payload ?? {};
  switch (e.kind) {
    case "created":
      return `as ${str(p.state) ?? "received"}`;
    case "state_changed":
      return `${str(p.from) ?? "?"} → ${str(p.to) ?? "?"}`;
    case "fw_flashed":
      return str(p.fw_version) ?? "";
    case "moved":
      return `to ${destination(p, names)}`;
    case "installed":
      return "into a parent unit";
    case "removed":
      return `from its parent, to ${destination(p, names)}`;
    case "identifier_added": {
      const kind = str(p.kind) as IdentifierKind | null;
      return `${kind ? IDENTIFIER_LABELS[kind] ?? kind : "identifier"} ${str(p.value) ?? ""}`.trim();
    }
    case "test_result":
      return str(p.result) ?? (p.passed === true ? "passed" : p.passed === false ? "failed" : "");
    default:
      return str(p.text) ?? "";
  }
}

type DialogKind = "note" | "modification" | "state" | "move";

/** History tab: the unit's event log, newest first, plus the hand-entry dialogs. */
export default function UnitHistory() {
  const { unit } = useUnitContext();
  const { data, isError, error } = useUnitEvents(unit.id);
  const { data: storageList } = useStorageLocations();
  const { data: placeList } = usePlaces();
  const names: Names = useMemo(
    () => ({
      storage: new Map((storageList ?? []).map(s => [s.id, s.name])),
      places: new Map((placeList ?? []).map(p => [p.id, p.name])),
    }),
    [storageList, placeList],
  );
  const events = useMemo(() => [...(data ?? [])].sort((a, b) => b.seq - a.seq), [data]);
  const [dialog, setDialog] = useState<DialogKind | null>(null);
  const close = () => setDialog(null);

  return (
    <div className="space-y-3">
      <div className="flex flex-wrap gap-2">
        <button type="button" className="btn" onClick={() => setDialog("note")}>Add note</button>
        <button type="button" className="btn" onClick={() => setDialog("modification")}>Record modification</button>
        <button type="button" className="btn" onClick={() => setDialog("state")}>Change state</button>
        <button type="button" className="btn" onClick={() => setDialog("move")}>Move</button>
      </div>
      {isError ? (
        <div className="text-danger text-sm">
          Failed to load history. {error instanceof ApiError ? error.userMessage : ""}
        </div>
      ) : (
        <ol className="card divide-y divide-border text-sm" aria-label="Unit history">
          {events.length === 0 && <li className="p-3 text-muted">{data ? "No events." : "Loading…"}</li>}
          {events.map(e => (
            <li key={e.id} className="p-3 flex flex-wrap gap-x-3 gap-y-1" data-testid="unit-event">
              <span className="text-muted tabular-nums w-40 shrink-0">{formatDateTime(e.occurred_at)}</span>
              <span className="font-medium">{EVENT_LABELS[e.kind] ?? e.kind}</span>
              <span className="min-w-0 flex-1 break-words whitespace-pre-wrap">{eventSummary(e, names)}</span>
              {str(e.payload?.comment) && (
                <span className="basis-full text-muted pl-0 md:pl-[10.75rem]">{str(e.payload.comment)}</span>
              )}
              {(e.station || e.actor_token_id) && (
                <span className="text-xs text-muted">
                  {e.station ? `station ${e.station}` : "via API token"}
                </span>
              )}
            </li>
          ))}
        </ol>
      )}
      {(dialog === "note" || dialog === "modification") && (
        <TextEventDialog unit={unit} kind={dialog} open onClose={close} />
      )}
      {dialog === "state" && <StateDialog unit={unit} open onClose={close} />}
      {dialog === "move" && <MoveDialog unit={unit} open onClose={close} />}
    </div>
  );
}
