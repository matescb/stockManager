import { useScanHandler } from "@/lib/scan/useScanHandler";

/** Deliver codes from a USB / Bluetooth hand scanner to `onScan` while the
 *  component is mounted. A thin wrapper over the scan hub
 *  (`lib/scan/hub.ts`) for a panel that owns a scan workflow.
 *
 *  Return the promise of an async `onScan`: the hub holds the next scan
 *  until it settles, so a reader in continuous mode cannot get a second
 *  scan in before the page has acted on the first. */
export function useKeyboardWedge(onScan: (code: string) => unknown, enabled = true): void {
  useScanHandler(onScan, { layer: "panel", enabled });
}
