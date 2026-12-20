/**
 * The last few hand-scanner scans, for the header's Scanner menu: "what
 * did I just scan, and what did the app make of it?". Kept per tab
 * (sessionStorage) and short — it is a glance, not a log.
 */
import { useSyncExternalStore } from "react";
import type { ScanEvent } from "./hub";

export type ScanRecord = {
  code: string;
  at: number;
  takenBy: ScanEvent["takenBy"];
  /** What the scan turned out to be, once known. */
  label?: string;
  /** Where it opened, when it opened something. */
  path?: string;
  ok?: boolean;
};

const KEY = "scanner:history";
const LIMIT = 10;

let records: ScanRecord[] = load();
const listeners = new Set<() => void>();

function load(): ScanRecord[] {
  try {
    const parsed: unknown = JSON.parse(sessionStorage.getItem(KEY) ?? "[]");
    return Array.isArray(parsed) ? (parsed as ScanRecord[]).slice(0, LIMIT) : [];
  } catch {
    return [];
  }
}

function commit(next: ScanRecord[]): void {
  records = next;
  try {
    sessionStorage.setItem(KEY, JSON.stringify(next));
  } catch {
    /* private mode / quota: the list just does not survive a reload */
  }
  for (const listener of listeners) listener();
}

/** Remember a delivered scan (newest first). */
export function recordScan(event: ScanEvent): void {
  // A result noted while the handler ran (see `noteScanResult`) is kept.
  const noted = records[0]?.code === event.code && records[0].takenBy === "none" ? records[0] : null;
  const record: ScanRecord = { ...noted, code: event.code, at: event.at, takenBy: event.takenBy };
  commit([record, ...(noted ? records.slice(1) : records)].slice(0, LIMIT));
}

/** Attach what a scan turned out to be. Called by the handler that
 *  resolved it, which runs before the hub reports the scan as delivered. */
export function noteScanResult(code: string, result: Pick<ScanRecord, "label" | "path" | "ok">): void {
  const record: ScanRecord = { code, at: Date.now(), takenBy: "none", ...result };
  commit([record, ...records].slice(0, LIMIT));
}

export function clearScanHistory(): void {
  commit([]);
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

export function useScanHistory(): ScanRecord[] {
  return useSyncExternalStore(subscribe, () => records);
}

/** A scan as one readable line: control characters become their Unicode
 *  pictures (␝ for GS) and long labels are cut. */
export function printableScan(code: string, max = 60): string {
  const visible = Array.from(code, ch => {
    const point = ch.charCodeAt(0);
    return point < 0x20 ? String.fromCharCode(0x2400 + point) : ch;
  }).join("");
  return visible.length > max ? `${visible.slice(0, max - 1)}…` : visible;
}
