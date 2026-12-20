/**
 * The serial scanner link for the whole app (see `serialScanner.ts` for
 * the port itself).
 *
 * A serial port can be open in one place only, and people keep several
 * stockManager tabs open. So:
 *   - one tab holds the port. Tabs agree on which through a Web Lock; when
 *     that tab closes, the next one waiting takes the port over. The tab
 *     where the user clicks Connect takes it at once, because only that
 *     tab holds the port the user picked.
 *   - a scan goes to the tab the user used last, not to the tab that
 *     happens to hold the port. Tabs report focus on a BroadcastChannel
 *     and the holder forwards the scan; if the chosen tab does not confirm
 *     it, the holder handles the scan itself.
 *   - a visible tab keeps the holder on time. A browser runs the timers of
 *     a hidden tab late, and the holder's retry after the scanner slept is
 *     a timer; messages are not held back, so a visible tab sends a "tick"
 *     every few seconds and the holder does its overdue work on each.
 *
 * "Connect" is remembered per browser (`localStorage`): on the next visit
 * the port the user granted is reopened without a prompt.
 */
import { useSyncExternalStore } from "react";
import { dispatchScan } from "./hub";
import { getSerial, SerialScanner, type SerialPortLike, type SerialStatus } from "./serialScanner";

export type SerialLinkStatus = "unsupported" | "off" | SerialStatus;

export type SerialLinkState = {
  status: SerialLinkStatus;
  /** This tab holds the port; otherwise another stockManager tab does. */
  here: boolean;
  /** Why the scanner is not reachable, in the browser's words. */
  problem: string | null;
};

type Message =
  | { t: "hello" }
  | { t: "status"; status: SerialStatus; problem: string | null }
  | { t: "focus"; tab: string }
  | { t: "gone"; tab: string }
  | { t: "scan"; to: string; id: string; code: string }
  | { t: "ack"; id: string }
  | { t: "enabled"; on: boolean }
  | { t: "retry" }
  | { t: "tick" };

const ENABLED_KEY = "scanner:serial";
const NAME = "stockmgr:serial-scanner";
/** How long the tab a scan was sent to has to confirm it. */
const ACK_MS = 400;
const TICK_MS = 3000;
const STATUSES: ReadonlySet<string> = new Set(["connecting", "connected", "waiting"]);

const TAB = `${Date.now().toString(36)}-${Math.random().toString(36).slice(2)}`;

let state: SerialLinkState = { status: getSerial() ? "off" : "unsupported", here: false, problem: null };
const listeners = new Set<() => void>();
let started = false;
let channel: BroadcastChannel | null = null;
/** Aborted when this tab stops wanting the port. */
let contention: AbortController | null = null;
let scanner: SerialScanner | null = null;
let focusedTab: string | null = null;
let scanSeq = 0;
let ticker: ReturnType<typeof setInterval> | undefined;
/** When a visible tab last said it is there. */
let lastTickAt = 0;
const unconfirmed = new Map<string, ReturnType<typeof setTimeout>>();

function set(next: Partial<SerialLinkState>): void {
  const merged = { ...state, ...next };
  if (merged.status === state.status && merged.here === state.here && merged.problem === state.problem) return;
  state = merged;
  for (const listener of listeners) listener();
}

function post(message: Message): void {
  try {
    channel?.postMessage(message);
  } catch {
    /* channel closed while the tab was going away */
  }
}

function isEnabled(): boolean {
  try {
    return localStorage.getItem(ENABLED_KEY) === "on";
  } catch {
    return false;
  }
}

function setEnabled(on: boolean): void {
  try {
    if (on) localStorage.setItem(ENABLED_KEY, "on");
    else localStorage.removeItem(ENABLED_KEY);
  } catch {
    /* private mode: the link lasts until the tab closes */
  }
}

function describe(error: unknown): string | null {
  return error instanceof Error && error.message ? error.message : null;
}

function isAbort(error: unknown): boolean {
  return error instanceof Error && error.name === "AbortError";
}

// ---------------------------------------------------------------------------
// Scans

function deliverHere(code: string): void {
  dispatchScan(code, "serial");
}

/** Send a scan to the tab the user used last. */
function route(code: string): void {
  const to = focusedTab;
  if (!channel || to === null || to === TAB) {
    deliverHere(code);
    return;
  }
  scanSeq += 1;
  const id = `${TAB}:${scanSeq}`;
  unconfirmed.set(
    id,
    setTimeout(() => {
      // That tab is gone (crashed, frozen): take the scan here instead.
      unconfirmed.delete(id);
      if (focusedTab === to) focusedTab = null;
      deliverHere(code);
    }, ACK_MS),
  );
  post({ t: "scan", to, id, code });
}

// ---------------------------------------------------------------------------
// Holding the port

/** A port the user granted earlier; a Bluetooth one first. */
async function grantedPort(): Promise<SerialPortLike | null> {
  const ports = (await getSerial()?.getPorts()) ?? [];
  return ports.find(port => port.getInfo?.().bluetoothServiceClassId !== undefined) ?? ports[0] ?? null;
}

async function hold(port: SerialPortLike, signal: AbortSignal): Promise<void> {
  const mine = new SerialScanner(port, {
    serial: getSerial(),
    // Nobody is looking at the app: not this tab, and no other tab lately.
    isIdle: () => document.visibilityState !== "visible" && Date.now() - lastTickAt > 2 * TICK_MS,
    onScan: route,
    onStatus: (status, error) => {
      if (scanner !== mine || signal.aborted) return;
      const problem = status === "waiting" ? describe(error) : null;
      set({ status, here: true, problem });
      post({ t: "status", status, problem });
    },
  });
  scanner = mine;
  const stop = () => void mine.stop();
  signal.addEventListener("abort", stop);
  // Ask who has focus: a tab that just took the port over does not know.
  post({ t: "hello" });
  try {
    await mine.start();
  } finally {
    signal.removeEventListener("abort", stop);
    if (scanner === mine) scanner = null;
  }
}

/** Wait for the port (or take it, with the port the user just picked) and
 *  hold it until told to stop. */
async function contend(chosen?: SerialPortLike): Promise<void> {
  contention?.abort();
  const mine = new AbortController();
  contention = mine;
  const lead = async () => {
    if (mine.signal.aborted) return;
    const port = chosen ?? (await grantedPort());
    if (mine.signal.aborted) return;
    if (!port) {
      // The browser no longer has a scanner granted to this site.
      setEnabled(false);
      post({ t: "enabled", on: false });
      set({ status: "off", here: false, problem: null });
      return;
    }
    await hold(port, mine.signal);
  };
  let takenOver = false;
  try {
    const locks = typeof navigator !== "undefined" ? navigator.locks : undefined;
    if (!locks) await lead();
    else if (chosen) await locks.request(NAME, { steal: true }, lead);
    else await locks.request(NAME, { signal: mine.signal }, lead);
  } catch (err) {
    // AbortError without our own abort: another tab took the port over.
    takenOver = isAbort(err) && !mine.signal.aborted;
    if (!isAbort(err)) console.error("serial scanner link failed", err);
  }
  if (!takenOver) return;
  mine.abort();
  if (contention !== mine || !started || !isEnabled()) return;
  set({ status: "connecting", here: false, problem: null });
  void contend();
}

// ---------------------------------------------------------------------------
// Other tabs

function isMessage(data: unknown): data is Message {
  return typeof data === "object" && data !== null && typeof (data as { t?: unknown }).t === "string";
}

function onMessage(event: MessageEvent): void {
  const message: unknown = event.data;
  if (!isMessage(message)) return;
  switch (message.t) {
    case "hello":
      if (state.here && STATUSES.has(state.status)) {
        post({ t: "status", status: state.status as SerialStatus, problem: state.problem });
      }
      if (document.hasFocus()) post({ t: "focus", tab: TAB });
      break;
    case "status":
      if (!state.here && isEnabled() && STATUSES.has(message.status)) {
        set({ status: message.status, problem: typeof message.problem === "string" ? message.problem : null });
      }
      break;
    case "focus":
      if (typeof message.tab === "string") focusedTab = message.tab;
      // Someone is back at the app: do not make them wait out a retry pause.
      scanner?.retryNow();
      break;
    case "gone":
      if (focusedTab === message.tab) focusedTab = null;
      break;
    case "scan":
      if (message.to === TAB && typeof message.code === "string") {
        post({ t: "ack", id: message.id });
        deliverHere(message.code);
      }
      break;
    case "ack": {
      const timer = unconfirmed.get(message.id);
      if (timer !== undefined) {
        clearTimeout(timer);
        unconfirmed.delete(message.id);
      }
      break;
    }
    case "enabled":
      if (message.on) {
        if (!contention || contention.signal.aborted) {
          set({ status: "connecting", here: false, problem: null });
          void contend();
        }
      } else {
        contention?.abort();
        set({ status: "off", here: false, problem: null });
      }
      break;
    case "retry":
      scanner?.retryNow();
      break;
    case "tick":
      lastTickAt = Date.now();
      scanner?.nudge();
      break;
  }
}

/** A visible tab that does not hold the port keeps the holder on time. */
function tick(): void {
  if (state.here || document.visibilityState !== "visible") return;
  if (state.status === "connected" || state.status === "waiting") post({ t: "tick" });
}

function onFocus(): void {
  focusedTab = TAB;
  post({ t: "focus", tab: TAB });
  scanner?.retryNow();
}

function onVisibility(): void {
  if (document.visibilityState === "visible") scanner?.retryNow();
}

function onPageHide(): void {
  post({ t: "gone", tab: TAB });
}

// ---------------------------------------------------------------------------
// Public

/** Start following the scanner link in this tab (mount once, in the app
 *  shell). Reconnects by itself when the user connected a scanner before.
 *  Returns the function that stops it. */
export function startSerialLink(): () => void {
  if (started) return stopSerialLink;
  if (!getSerial()) {
    set({ status: "unsupported", here: false, problem: null });
    return () => undefined;
  }
  started = true;
  channel = typeof BroadcastChannel === "undefined" ? null : new BroadcastChannel(NAME);
  channel?.addEventListener("message", onMessage);
  window.addEventListener("focus", onFocus);
  window.addEventListener("pagehide", onPageHide);
  document.addEventListener("visibilitychange", onVisibility);
  ticker = setInterval(tick, TICK_MS);
  if (document.hasFocus()) onFocus();
  if (isEnabled()) {
    set({ status: "connecting", here: false, problem: null });
    post({ t: "hello" });
    void contend();
  } else {
    set({ status: "off", here: false, problem: null });
  }
  return stopSerialLink;
}

export function stopSerialLink(): void {
  if (!started) return;
  started = false;
  contention?.abort();
  contention = null;
  post({ t: "gone", tab: TAB });
  channel?.removeEventListener("message", onMessage);
  channel?.close();
  channel = null;
  window.removeEventListener("focus", onFocus);
  window.removeEventListener("pagehide", onPageHide);
  document.removeEventListener("visibilitychange", onVisibility);
  clearInterval(ticker);
  for (const timer of unconfirmed.values()) clearTimeout(timer);
  unconfirmed.clear();
  set({ status: getSerial() ? "off" : "unsupported", here: false, problem: null });
}

/** Let the user pick the scanner and connect to it. Must be called from a
 *  click: the browser shows its own device chooser. Resolves false when
 *  the user closed the chooser without picking anything. */
export async function connectSerialScanner(): Promise<boolean> {
  const serial = getSerial();
  if (!serial) return false;
  let port: SerialPortLike;
  try {
    port = await serial.requestPort();
  } catch (err) {
    if (err instanceof Error && err.name === "NotFoundError") return false;
    throw err;
  }
  setEnabled(true);
  post({ t: "enabled", on: true });
  set({ status: "connecting", here: true, problem: null });
  void contend(port);
  return true;
}

/** Close the port in whichever tab holds it and stop reconnecting. */
export function disconnectSerialScanner(): void {
  setEnabled(false);
  post({ t: "enabled", on: false });
  contention?.abort();
  set({ status: getSerial() ? "off" : "unsupported", here: false, problem: null });
}

/** Try the scanner now, in whichever tab holds the port. */
export function retrySerialScanner(): void {
  scanner?.retryNow();
  post({ t: "retry" });
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

export function useSerialLink(): SerialLinkState {
  return useSyncExternalStore(subscribe, () => state);
}

/** For tests. */
export function serialLinkState(): SerialLinkState {
  return state;
}
