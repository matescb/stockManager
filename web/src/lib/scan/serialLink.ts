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
 *     and the holder offers the scan to that tab ("scan"), which claims it
 *     ("claim") and acts only once the holder confirms ("go"). A claim
 *     that comes too late gets no "go": the holder has handled the scan
 *     itself by then, so no scan is ever handled twice.
 *   - a visible tab keeps the holder on time. A browser runs the timers of
 *     a hidden tab late, and the holder's retry after the scanner slept is
 *     a timer; messages are not held back, so a visible tab sends a "tick"
 *     every few seconds and the holder does its overdue work on each.
 *
 * "Connect" is remembered per browser (`localStorage`): on the next visit
 * the port the user granted is reopened without a prompt.
 */
import { useSyncExternalStore } from "react";
import { deliverUntypedScan } from "./untyped";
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
  | { t: "status"; term: number; status: SerialStatus; problem: string | null }
  | { t: "focus"; tab: string }
  | { t: "gone"; tab: string }
  | { t: "scan"; to: string; id: string; code: string }
  | { t: "claim"; id: string }
  | { t: "go"; id: string }
  | { t: "enabled"; on: boolean }
  | { t: "retry" }
  | { t: "tick" };

const ENABLED_KEY = "scanner:serial";
const NAME = "stockmgr:serial-scanner";
/** How long the tab a scan was offered to has to claim it. */
const CLAIM_MS = 400;
/** How long a tab keeps an offered scan while waiting for "go". */
const OFFER_KEPT_MS = 5000;
const TICK_MS = 3000;
/** How often to look again when the browser offers no port at all. */
const PORT_WAIT_MS = 3000;
/** A tab switch retries a sleeping scanner at once, but not more often. */
const FOCUS_RETRY_MIN_MS = 1000;
const NO_PORT =
  "The browser has no scanner for this site right now. If this stays, click Disconnect and connect it again.";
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
/** Scans this tab offered to another tab and still owns. */
const offered = new Map<string, ReturnType<typeof setTimeout>>();
/** Scans another tab offered to this one, waiting for its "go". */
const claimed = new Map<string, { code: string; timer: ReturnType<typeof setTimeout> }>();
/** When this tab got the port; orders the status reports of two holders. */
let term = 0;
/** The newest holder this tab has heard from. */
let seenTerm = 0;
/** Ends the wait for a port to show up. */
let portWake: (() => void) | null = null;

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
  deliverUntypedScan(code, "serial");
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
  offered.set(
    id,
    setTimeout(() => {
      // That tab did not claim it (gone, frozen, busy): take the scan here.
      offered.delete(id);
      if (focusedTab === to) focusedTab = null;
      deliverHere(code);
    }, CLAIM_MS),
  );
  post({ t: "scan", to, id, code });
}

function live(): boolean {
  return contention !== null && !contention.signal.aborted;
}

// ---------------------------------------------------------------------------
// Holding the port

/** A port the user granted earlier; a Bluetooth one first. */
async function grantedPort(): Promise<SerialPortLike | null> {
  const ports = (await getSerial()?.getPorts()) ?? [];
  return ports.find(port => port.getInfo?.().bluetoothServiceClassId !== undefined) ?? ports[0] ?? null;
}

function report(status: SerialStatus, problem: string | null): void {
  set({ status, here: true, problem });
  post({ t: "status", term, status, problem });
}

/** Wait until the browser offers a granted port. It lists none while a USB
 *  scanner is unplugged (and possibly while Bluetooth is off), which is no
 *  reason to forget that the user connected one. */
async function awaitPort(signal: AbortSignal): Promise<SerialPortLike | null> {
  const serial = getSerial();
  for (;;) {
    const port = await grantedPort();
    if (port || signal.aborted) return signal.aborted ? null : port;
    report("waiting", NO_PORT);
    await new Promise<void>(resolve => {
      const done = () => {
        clearTimeout(timer);
        signal.removeEventListener("abort", done);
        serial?.removeEventListener("connect", done);
        portWake = null;
        resolve();
      };
      const timer = setTimeout(done, PORT_WAIT_MS);
      signal.addEventListener("abort", done);
      serial?.addEventListener("connect", done);
      portWake = done;
    });
    if (signal.aborted) return null;
  }
}

/** Keep only the port the user just picked, so a later visit cannot
 *  reopen an older choice instead. */
async function forgetOtherPorts(keep: SerialPortLike): Promise<void> {
  try {
    const ports = (await getSerial()?.getPorts()) ?? [];
    await Promise.all(ports.filter(port => port !== keep).map(port => port.forget?.().catch(() => undefined)));
  } catch {
    /* the permission list is the browser's; a failure here changes nothing */
  }
}

async function hold(port: SerialPortLike, signal: AbortSignal): Promise<void> {
  const mine = new SerialScanner(port, {
    serial: getSerial(),
    // Nobody is looking at the app: not this tab, and no other tab lately.
    isIdle: () => document.visibilityState !== "visible" && Date.now() - lastTickAt > 2 * TICK_MS,
    onScan: route,
    onStatus: (status, error) => {
      if (scanner !== mine || signal.aborted) return;
      report(status, status === "waiting" ? describe(error) : null);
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
    term = Date.now();
    const port = chosen ?? (await awaitPort(mine.signal));
    if (!port || mine.signal.aborted) return;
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
  if (mine.signal.aborted) return;
  // Still marked as wanting the port, but no longer in line for it.
  mine.abort();
  if (contention !== mine) return;
  contention = null;
  if (takenOver && started && isEnabled()) {
    set({ status: "connecting", here: false, problem: null });
    void contend();
  } else {
    set({ status: "off", here: false, problem: null });
  }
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
      if (state.here && live() && STATUSES.has(state.status)) {
        post({ t: "status", term, status: state.status as SerialStatus, problem: state.problem });
      }
      if (document.hasFocus()) post({ t: "focus", tab: TAB });
      break;
    case "status":
      // Only a tab that is in line for the port shows the holder's state,
      // and never an older holder's after a newer one has spoken.
      if (typeof message.term !== "number" || message.term < seenTerm) break;
      seenTerm = message.term;
      if (!state.here && live() && STATUSES.has(message.status)) {
        set({ status: message.status, problem: typeof message.problem === "string" ? message.problem : null });
      }
      break;
    case "focus":
      if (typeof message.tab === "string") focusedTab = message.tab;
      // Someone is back at the app: do not make them wait out a retry pause.
      scanner?.retryNow(FOCUS_RETRY_MIN_MS);
      break;
    case "gone":
      if (focusedTab === message.tab) focusedTab = null;
      break;
    case "scan":
      if (message.to === TAB && typeof message.code === "string" && typeof message.id === "string") {
        const id = message.id;
        claimed.set(id, { code: message.code, timer: setTimeout(() => claimed.delete(id), OFFER_KEPT_MS) });
        post({ t: "claim", id });
      }
      break;
    case "claim": {
      // Still ours to give: the other tab takes it. Too late: we already
      // handled it, and the other tab hears nothing and drops it.
      const timer = offered.get(message.id);
      if (timer === undefined) break;
      clearTimeout(timer);
      offered.delete(message.id);
      post({ t: "go", id: message.id });
      break;
    }
    case "go": {
      const mine = claimed.get(message.id);
      if (!mine) break;
      clearTimeout(mine.timer);
      claimed.delete(message.id);
      deliverHere(mine.code);
      break;
    }
    case "enabled":
      if (message.on) {
        if (!live()) {
          set({ status: "connecting", here: false, problem: null });
          void contend();
        }
      } else {
        contention?.abort();
        contention = null;
        set({ status: "off", here: false, problem: null });
      }
      break;
    case "retry":
      portWake?.();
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
  scanner?.retryNow(FOCUS_RETRY_MIN_MS);
}

function onVisibility(): void {
  if (document.visibilityState === "visible") scanner?.retryNow(FOCUS_RETRY_MIN_MS);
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
  for (const timer of offered.values()) clearTimeout(timer);
  offered.clear();
  for (const { timer } of claimed.values()) clearTimeout(timer);
  claimed.clear();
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
  await forgetOtherPorts(port);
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
  contention = null;
  set({ status: getSerial() ? "off" : "unsupported", here: false, problem: null });
}

/** Try the scanner now, in whichever tab holds the port. */
export function retrySerialScanner(): void {
  portWake?.();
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
