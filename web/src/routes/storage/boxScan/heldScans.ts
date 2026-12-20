/**
 * Bags scanned on the Receive page before a box was. They are handed to
 * that box's intake through router state and added there one by one.
 *
 * A sticker is kept as its code and a label as its raw text, so the intake
 * page reads each the way it would have read the scan itself.
 */
export type HeldScan =
  | { kind: "sticker"; code: string; label: string }
  | { kind: "label"; raw: string; label: string };

export type HeldScansState = { heldScans: HeldScan[] };

/** More than a hand holds; the oldest is refused, not dropped silently. */
export const MAX_HELD = 30;

export function heldKey(held: HeldScan): string {
  return held.kind === "sticker" ? `sticker:${held.code}` : `label:${held.raw}`;
}

function isHeld(value: unknown): value is HeldScan {
  if (!value || typeof value !== "object") return false;
  const v = value as Record<string, unknown>;
  if (typeof v.label !== "string") return false;
  if (v.kind === "sticker") return typeof v.code === "string" && v.code.length > 0;
  return v.kind === "label" && typeof v.raw === "string" && v.raw.length > 0;
}

const STORE_KEY = "receive:held";

/** The waiting list, kept for the tab: leaving the Receive page by accident
 *  does not lose it. Session storage, like the intake draft. */
export function loadHeld(): HeldScan[] {
  try {
    return heldFromState({ heldScans: JSON.parse(sessionStorage.getItem(STORE_KEY) ?? "null") });
  } catch {
    return [];
  }
}

export function saveHeld(held: HeldScan[]): void {
  try {
    if (held.length === 0) sessionStorage.removeItem(STORE_KEY);
    else sessionStorage.setItem(STORE_KEY, JSON.stringify(held));
  } catch {
    /* quota / private mode: the list is then only as durable as the page */
  }
}

/** The held bags in a router `location.state`, or none. The state is
 *  whatever the previous page (or a stale history entry) left there, so
 *  its shape is checked rather than trusted. */
export function heldFromState(state: unknown): HeldScan[] {
  if (!state || typeof state !== "object") return [];
  const list = (state as { heldScans?: unknown }).heldScans;
  return Array.isArray(list) ? list.filter(isHeld).slice(0, MAX_HELD) : [];
}
