/**
 * Hand-scanner support for the whole app: the default answer to a scan on
 * any page ("open what it names") and the header's Scanner menu.
 *
 * A page with its own scan workflow (box intake, audit) registers above
 * this handler and keeps its scans; everything else lands here. See
 * `lib/scan/hub.ts` for who gets a scan.
 */
import { useCallback, useEffect, useRef, useState } from "react";
import { Link, useLocation, useNavigate } from "react-router-dom";
import { ScanBarcode, Volume2, VolumeX } from "lucide-react";
import { toast } from "sonner";
import { ApiError } from "@/lib/api";
import { scanBarrierRaised, subscribeScans } from "@/lib/scan/hub";
import { noteScanResult, printableScan, recordScan, useScanHistory } from "@/lib/scan/history";
import { resolveScan } from "@/lib/scan/resolve";
import { retrySerialScanner, startSerialLink, useSerialLink } from "@/lib/scan/serialLink";
import { useScanHandler } from "@/lib/scan/useScanHandler";
import {
  isScanSoundMuted,
  playScannerReady,
  playScanSound,
  primeScanAudio,
  setScanSoundMuted,
} from "./scanSounds";
import { SerialStatusDot, serialStatusText } from "./SerialLinkCard";

export const OPEN_PALETTE_EVENT = "stockmgr:openCommandPalette";
export const CLOSE_PALETTE_EVENT = "stockmgr:closeCommandPalette";

/** Router state `/parts/scan-import` reads to start with a scan queued. */
export type QueuedScanState = { queuedScan?: string };

const BLOCKED_TITLE = "Close the dialog first";
const BLOCKED_DETAIL = "A scan cannot open something while a dialog is waiting for an answer.";
// After opening a page, how long the next scan is held so the page's own
// scan handler (box intake, audit) is mounted before it arrives.
const PAGE_SETTLE_MS = 300;
// A link that keeps dropping must not sound off every few seconds.
const READY_NOTICE_GAP_MS = 10_000;

/** Mount once, inside the authenticated shell. */
export function useGlobalScan(): void {
  const navigate = useNavigate();
  const location = useLocation();
  const locationKey = useRef(location.key);
  locationKey.current = location.key;
  const unmounted = useRef<AbortController | null>(null);
  useEffect(() => {
    const controller = new AbortController();
    unmounted.current = controller;
    return () => controller.abort();
  }, []);

  // Browsers only let audio start after a user gesture.
  useEffect(() => primeScanAudio(), []);

  // A scanner connected directly (serial): reopen it, and say when it is
  // back after a sleep. Someone who woke it with the trigger is looking at
  // the bench, not the screen, so the tab holding the port plays a tone.
  useEffect(() => startSerialLink(), []);
  const link = useSerialLink();
  const linkWas = useRef(link.status);
  const readyNoticeAt = useRef(-Infinity);
  useEffect(() => {
    const was = linkWas.current;
    linkWas.current = link.status;
    if (link.status !== "connected" || was !== "waiting") return;
    if (Date.now() - readyNoticeAt.current < READY_NOTICE_GAP_MS) return;
    readyNoticeAt.current = Date.now();
    if (link.here) playScannerReady();
    if (document.visibilityState === "visible") toast.success("Scanner connected", { duration: 2000 });
  }, [link.status, link.here]);

  useEffect(
    () =>
      subscribeScans(event => {
        recordScan(event);
        if (event.takenBy === "blocked") {
          playScanSound("error");
          toast.error(BLOCKED_TITLE, { description: BLOCKED_DETAIL });
          return;
        }
        // A page took a scan typed into the search palette: get the
        // palette out of the way of what the page did with it.
        if (event.takenBy !== "none" && event.takenBy !== "global") {
          window.dispatchEvent(new CustomEvent(CLOSE_PALETTE_EVENT));
        }
      }),
    [],
  );

  const onScan = useCallback(
    async (code: string) => {
      const signal = unmounted.current?.signal;
      const scannedAt = locationKey.current;
      try {
        const target = await resolveScan(code, { signal });
        if (signal?.aborted) return;
        // The lookup took a moment. A dialog opened meanwhile must not have
        // the page changed underneath it, and someone who has moved on to
        // another page is not pulled away from it.
        if (scanBarrierRaised()) {
          playScanSound("error");
          noteScanResult(code, { label: "Blocked by a dialog", ok: false });
          toast.error(BLOCKED_TITLE, { description: BLOCKED_DETAIL });
          return;
        }
        if (target.kind === "unknown") {
          playScanSound("error");
          noteScanResult(code, { label: "Not recognised", ok: false });
          const state: QueuedScanState = { queuedScan: code };
          toast.error("Nothing here matches that scan", {
            description: printableScan(target.text),
            action: {
              label: "Search",
              onClick: () =>
                window.dispatchEvent(new CustomEvent(OPEN_PALETTE_EVENT, { detail: { query: target.text } })),
            },
            cancel: { label: "Add part", onClick: () => navigate("/parts/scan-import", { state }) },
          });
          return;
        }
        if (locationKey.current !== scannedAt) {
          // Still in the Scanner menu, with its link, for whoever wants it.
          noteScanResult(code, { label: target.label, path: target.path, ok: true });
          return;
        }
        playScanSound("success");
        noteScanResult(code, { label: target.label, path: target.path, ok: true });
        window.dispatchEvent(new CustomEvent(CLOSE_PALETTE_EVENT));
        navigate(target.path);
        toast.success(target.label, { duration: 2500 });
        await new Promise(resolve => setTimeout(resolve, PAGE_SETTLE_MS));
      } catch (err) {
        if (signal?.aborted) return;
        playScanSound("error");
        noteScanResult(code, { label: "Lookup failed", ok: false });
        toast.error(err instanceof ApiError ? err.userMessage : "Could not look up that scan");
      }
    },
    [navigate],
  );
  useScanHandler(onScan, { layer: "global" });
}

function timeOf(at: number): string {
  return new Date(at).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" });
}

/** Header button: recent scans, the mute toggle, and the way to the
 *  scanner test page. */
export function ScannerMenu() {
  const [open, setOpen] = useState(false);
  const [muted, setMuted] = useState(isScanSoundMuted);
  const history = useScanHistory();
  const link = useSerialLink();
  const linked = link.status === "connecting" || link.status === "connected" || link.status === "waiting";
  const location = useLocation();
  const root = useRef<HTMLDivElement | null>(null);

  useEffect(() => setOpen(false), [location.pathname]);

  useEffect(() => {
    if (!open) return undefined;
    setMuted(isScanSoundMuted());
    function onPointerDown(e: PointerEvent) {
      if (root.current && e.target instanceof Node && !root.current.contains(e.target)) setOpen(false);
    }
    function onKeyDown(e: KeyboardEvent) {
      if (e.key === "Escape") setOpen(false);
    }
    window.addEventListener("pointerdown", onPointerDown);
    window.addEventListener("keydown", onKeyDown);
    return () => {
      window.removeEventListener("pointerdown", onPointerDown);
      window.removeEventListener("keydown", onKeyDown);
    };
  }, [open]);

  function toggleMuted() {
    setScanSoundMuted(!muted);
    setMuted(!muted);
  }

  return (
    <div className="relative" ref={root}>
      <button
        type="button"
        className="btn-ghost btn-sm"
        aria-label="Scanner"
        title={linked ? `Scanner: ${serialStatusText(link).toLowerCase()}` : "Scanner"}
        aria-haspopup="dialog"
        aria-expanded={open}
        onClick={() => setOpen(o => !o)}
      >
        <span className="relative inline-flex">
          <ScanBarcode size={16} />
          {linked && (
            <span className="absolute -right-1 -top-1" data-testid="scanner-link-dot">
              <SerialStatusDot status={link.status} />
            </span>
          )}
        </span>
      </button>
      {open && (
        <div
          className="absolute right-0 top-full mt-1 z-30 card p-3 w-80 space-y-3"
          role="dialog"
          aria-label="Scanner"
        >
          <div className="flex items-center justify-between gap-2">
            <h2 className="section-title">Recent scans</h2>
            <button type="button" className="btn-ghost btn-sm" onClick={toggleMuted} aria-pressed={muted}>
              {muted ? <VolumeX size={14} /> : <Volume2 size={14} />}
              {muted ? "Muted" : "Sound on"}
            </button>
          </div>
          {history.length === 0 ? (
            <p className="text-sm text-muted">
              Nothing scanned yet. Scan a label on any page and it opens what the label names.
            </p>
          ) : (
            <ul className="space-y-1.5 text-sm">
              {history.map(record => (
                <li key={`${record.at}-${record.code}`} className="flex items-baseline gap-2">
                  <span className="text-xs text-muted tabular-nums shrink-0">{timeOf(record.at)}</span>
                  <span className="min-w-0 flex-1">
                    {record.path ? (
                      <Link to={record.path} className="block truncate text-accent hover:underline">
                        {record.label}
                      </Link>
                    ) : (
                      <span className={record.ok === false ? "block truncate text-danger" : "block truncate"}>
                        {record.label ?? (record.takenBy === "blocked" ? "Blocked by a dialog" : "Used by this page")}
                      </span>
                    )}
                    <span className="block truncate font-mono text-xs text-muted">{printableScan(record.code)}</span>
                  </span>
                </li>
              ))}
            </ul>
          )}
          {linked && (
            <div className="flex items-center gap-2 text-sm">
              <SerialStatusDot status={link.status} />
              <span className="min-w-0 flex-1">
                {link.status === "waiting" ? "Scanner asleep. Pull the trigger to wake it." : serialStatusText(link)}
              </span>
              {link.status === "waiting" && (
                <button type="button" className="btn-ghost btn-sm" onClick={retrySerialScanner}>
                  Try now
                </button>
              )}
            </div>
          )}
          <Link to="/settings/scanner" className="btn btn-sm w-full justify-center">
            Scanner setup and test
          </Link>
        </div>
      )}
    </div>
  );
}
