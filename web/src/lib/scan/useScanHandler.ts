import { createContext, useContext, useEffect, useRef, useState } from "react";
import {
  raiseScanBarrier,
  registerScanHandler,
  reserveScanScope,
  type ScanHandler,
  type ScanLayer,
} from "./hub";

/** The scan scope of the modal a component is rendered inside, if any.
 *  Handlers registered under it stay reachable while that modal is open. */
export const ScanScopeContext = createContext<number | null>(null);

type Options = {
  /** Default "page". A panel that owns a scan workflow uses "panel"; a
   *  component that renders its own `Modal` and wants scans while it is
   *  open uses "dialog" with `enabled` following the modal's `open`: the
   *  handler must be enabled after the modal opens, each time. */
  layer?: ScanLayer;
  enabled?: boolean;
};

/** Receive hand-scanner scans while mounted and enabled. See `hub.ts` for
 *  who wins when several handlers are mounted. */
export function useScanHandler(handler: ScanHandler, { layer = "page", enabled = true }: Options = {}): void {
  const latest = useRef(handler);
  latest.current = handler;
  const scope = useContext(ScanScopeContext);
  useEffect(() => {
    if (!enabled) return undefined;
    return registerScanHandler(() => latest.current, layer, scope);
  }, [enabled, layer, scope]);
}

/** Keep scans away from everything underneath while `open` (a modal).
 *  Returns the scope to provide through `ScanScopeContext`. */
export function useScanBarrier(open: boolean): number {
  const [scope] = useState(reserveScanScope);
  useEffect(() => {
    if (!open) return undefined;
    return raiseScanBarrier(scope);
  }, [open, scope]);
  return scope;
}
