/**
 * Turn what a reader delivered into a unit code. A printed unit label's QR
 * encodes the scan URL (`https://…/c/<code>`), so a wedge reader types the
 * whole URL; a 1D barcode or a hand-typed entry is the bare code. Both end
 * up as the bare code, which `/units/by-code/{code}` normalises.
 */
export function codeFromScan(raw: string): string {
  const value = raw.trim();
  const match = /\/c\/([^/?#\s]+)/.exec(value);
  return match ? decodeURIComponent(match[1]) : value;
}
