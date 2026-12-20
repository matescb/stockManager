/** Putting a blank sticker on a bag that was saved from its own label. */
import { ApiError } from "@/lib/api";
import type { IntakeRow } from "./intakeRows";

/**
 * The bag a blank-sticker row may be put on: the one that was scanned just
 * before it (`afterRowId`, recorded when the sticker was scanned), if that
 * bag is still in the list, saved, and carries no sticker the page knows
 * of. Null for any other row.
 *
 * Only that bag, because it is the one in the operator's hand, and binding
 * is permanent. It is found by id, never by position: removing or undoing
 * a row must not move the offer to an older bag.
 */
export function bindTargetFor(rows: IntakeRow[], row: IntakeRow): IntakeRow | null {
  if (!row.code || row.mpn || !row.afterRowId) return null;
  if (row.phase !== "needs_mpn" || row.resolve?.status !== "blank_code") return null;
  const previous = rows.find(r => r.id === row.afterRowId);
  if (!previous || previous.phase !== "saved" || !previous.result?.lot_id) return null;
  if (previous.code || previous.boundCode) return null;
  return previous;
}

/** Which bag the offer names: two bags of one part differ by lot and count. */
export function bindLabel(bag: IntakeRow): string {
  const name = bag.result?.part.name ?? bag.mpn;
  return [name, bag.lotName, bag.quantity > 0 ? `qty ${bag.quantity}` : null].filter(Boolean).join(" · ");
}

export function bindErrorText(error: unknown): string {
  if (!(error instanceof ApiError)) return "Could not put the sticker on that bag";
  const existing = (error.body as { existing_code?: unknown } | null)?.existing_code;
  if (typeof existing === "string") return `That bag already carries sticker ${existing}`;
  return error.userMessage;
}
