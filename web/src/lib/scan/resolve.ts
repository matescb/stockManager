/**
 * What a scan names, from any page.
 *
 * The client's part is to say what KIND of text the scanner produced — the
 * app's own label, a distributor bag label, or plain text — and to compute
 * the bag signature (the label parser exists only here). The server then
 * answers in one request (`GET /api/scan/resolve`,
 * `backend/app/domain/stock/scan_lookup.py`), with one rule for what a
 * code looks like and one precedence: object code, known bag, exact MPN.
 */
import { api, ApiError } from "@/lib/api";
import { bagSignature, parseBagCode, type BagCode } from "@/lib/bagCode";
import { objectPath } from "./paths";

/** The query `GET /api/scan/resolve` takes. */
export type ScanQuery = { code?: string; bag_signature?: string; mpn?: string };

type PartSummary = { id: string; name: string; mpn: string | null };

type ServerAnswer =
  | { kind: "object"; code: string; entity_type: string; entity_id: string; name: string | null }
  | { kind: "blank_code"; code: string; label_kind: string | null }
  | {
      kind: "bag";
      entity_type: string;
      entity_id: string;
      name: string;
      part: PartSummary;
      lot_id: string | null;
      lot_name: string | null;
    }
  | { kind: "part"; entity_type: string; entity_id: string; name: string; part: PartSummary }
  | { kind: "unknown" };

export type ScanTarget =
  | {
      kind: "object" | "bag" | "part";
      /** Where to go. */
      path: string;
      /** What to call it in a toast. */
      label: string;
      entityType: string;
      entityId: string;
      /** The object code that was scanned (kind "object" only). */
      code?: string;
    }
  | { kind: "blank_code"; path: string; label: string; code: string }
  | {
      kind: "unknown";
      /** The best text to search for: the label's part number, else the scan. */
      text: string;
      /** Set when the scan was a distributor bag label. */
      bag: BagCode | null;
    };

const LABEL_URL = /\/c\/([A-Za-z0-9_-]+)\/?$/;
const BAG_HEADER = /^\[\)>/;
// EOT, FS, GS, RS, US: the control characters a distributor label carries.
const SEPARATOR_CODES = new Set([0x04, 0x1c, 0x1d, 0x1e, 0x1f]);
// Longer than any code or sane part number: not worth a request.
const MAX_PLAIN_LENGTH = 200;

/** The code in a label QR's `…/c/<code>` URL, or null. The host is not
 *  checked here: the server accepts only its own base URL. */
export function codeFromLabelUrl(text: string): string | null {
  if (!/^https?:\/\//i.test(text)) return null;
  const match = LABEL_URL.exec(text);
  return match ? match[1] : null;
}

/** True when the text starts with the ECIA label header `[)>`. */
export function hasBagHeader(raw: string): boolean {
  return BAG_HEADER.test(raw.trim());
}

/** True when the text carries a label's control separators. */
export function hasSeparators(raw: string): boolean {
  for (let i = 0; i < raw.length; i += 1) {
    if (SEPARATOR_CODES.has(raw.charCodeAt(i))) return true;
  }
  return false;
}

/** A distributor bag label (ECIA header or control separators), as opposed
 *  to plain text. */
export function isBagLabel(raw: string): boolean {
  return hasBagHeader(raw) || hasSeparators(raw);
}

/** Turn a raw scan into the server query, or null when the scan cannot
 *  name anything here (someone else's web link, empty, absurdly long). */
export async function scanQuery(raw: string): Promise<{ query: ScanQuery | null; bag: BagCode | null }> {
  const text = raw.trim();
  if (!text) return { query: null, bag: null };
  if (/^https?:\/\//i.test(text)) {
    return { query: codeFromLabelUrl(text) ? { code: text } : null, bag: null };
  }
  if (isBagLabel(raw)) {
    const bag = parseBagCode(raw);
    const signature = await bagSignature(raw);
    const mpn = bag.mpn.trim();
    const query: ScanQuery = {};
    if (signature) query.bag_signature = signature;
    if (mpn) query.mpn = mpn;
    return { query: Object.keys(query).length ? query : null, bag };
  }
  if (text.length > MAX_PLAIN_LENGTH) return { query: null, bag: null };
  // Plain text is a bare code (a board label's DataMatrix) or a part
  // number; they can look alike, so the server is asked both ways.
  return { query: { code: text, mpn: text }, bag: null };
}

// 8.5 s in all: under the hub's handler timeout, so a retried scan is
// still the one in hand when the next is delivered.
const RETRY_DELAYS_MS = [1000, 2500, 5000];

function pause(ms: number, signal?: AbortSignal): Promise<void> {
  return new Promise((resolve, reject) => {
    if (signal?.aborted) {
      reject(signal.reason);
      return;
    }
    const onAbort = () => {
      clearTimeout(timer);
      reject(signal?.reason);
    };
    const timer = setTimeout(() => {
      signal?.removeEventListener("abort", onAbort);
      resolve();
    }, ms);
    signal?.addEventListener("abort", onAbort, { once: true });
  });
}

async function ask(query: ScanQuery, signal?: AbortSignal): Promise<ServerAnswer> {
  const params = new URLSearchParams(query as Record<string, string>);
  for (let attempt = 0; ; attempt += 1) {
    try {
      return await api.get<ServerAnswer>(`/scan/resolve?${params}`, { signal });
    } catch (err) {
      // Rate limited: a reader in continuous mode outran the allowance.
      // The scan is kept and asked again rather than dropped.
      const delay = RETRY_DELAYS_MS[attempt];
      if (!(err instanceof ApiError) || err.status !== 429 || delay === undefined) throw err;
      await pause(delay, signal);
    }
  }
}

function describe(answer: Exclude<ServerAnswer, { kind: "unknown" } | { kind: "blank_code" }>): string {
  if (answer.kind === "bag" && answer.lot_name) return `${answer.name} — ${answer.lot_name}`;
  if (answer.kind === "object") return answer.name ?? answer.code;
  return answer.name;
}

export async function resolveScan(raw: string, options: { signal?: AbortSignal } = {}): Promise<ScanTarget> {
  const { query, bag } = await scanQuery(raw);
  const unknown: ScanTarget = { kind: "unknown", text: bag?.mpn.trim() || raw.trim(), bag };
  if (!query) return unknown;
  const answer = await ask(query, options.signal);
  if (answer.kind === "unknown") return unknown;
  if (answer.kind === "blank_code") {
    return {
      kind: "blank_code",
      code: answer.code,
      path: `/c/${encodeURIComponent(answer.code)}`,
      label: `Blank sticker ${answer.code}`,
    };
  }
  const path = objectPath(answer.entity_type, answer.entity_id);
  // A type this build cannot open: the frontend is older than the backend.
  if (!path) return unknown;
  return {
    kind: answer.kind,
    path,
    label: describe(answer),
    entityType: answer.entity_type,
    entityId: answer.entity_id,
    ...(answer.kind === "object" ? { code: answer.code } : {}),
  };
}
