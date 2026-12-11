/**
 * Pre-printed unit labels (ADR-0038 intake). A label carries the object
 * code, either bare (`7K2M-9QX4`) or as the label URL (`…/c/7K2M9QX4`).
 * Normalisation mirrors `backend/app/domain/codes/service.py::normalize_code`
 * so the dialog's duplicate check agrees with the server's.
 */

const CROCKFORD = /^[0-9ABCDEFGHJKMNPQRSTVWXYZ]{4,16}$/;
const ALIASES: Record<string, string> = { I: "1", L: "1", O: "0" };
const LABEL_URL = /\/c\/([A-Za-z0-9_-]+)\/?$/;

export function normalizeUnitCode(raw: string): string {
  return raw
    .toUpperCase()
    .replace(/[\s\-_]/g, "")
    .replace(/[ILO]/g, ch => ALIASES[ch] ?? ch);
}

/** The normalised code a scan names, or null if it is not a unit label. */
export function codeFromScan(raw: string): string | null {
  const text = raw.trim();
  const url = /^https?:\/\//i.test(text) ? LABEL_URL.exec(text) : null;
  const code = normalizeUnitCode(url ? url[1] : text);
  return CROCKFORD.test(code) ? code : null;
}
