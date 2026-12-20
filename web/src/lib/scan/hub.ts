/**
 * The scan hub: ONE keyboard listener for hand scanners, for the whole app.
 *
 * A scanner on a serial link (`serialLink.ts`) and the camera hand their
 * scans in through `dispatchScan`; everything below about keys is for a
 * scanner in keyboard mode, and everything about handlers is for both.
 *
 * A hand scanner is a keyboard. Before the hub each page that wanted scans
 * mounted its own listener, so a scan worked on two pages and did nothing
 * on the others. The hub listens once (capture phase, on `window`), turns
 * a burst of keys into a scan (`WedgeBuffer`) and hands it to exactly one
 * handler.
 *
 * Who gets the scan: handlers register in a layer —
 * `global < page < panel < dialog` — and the highest layer wins; inside a
 * layer the handler that was enabled last wins. A handler that returns the
 * string "pass" (synchronously) hands the scan on to the next one. Scans
 * are delivered strictly one at a time: the hub waits for an async handler
 * before it delivers the next scan, so a reader in continuous mode cannot
 * make two scans race through the same page state.
 *
 * Barriers: an open `Modal` raises a barrier. Handlers below it stop
 * receiving scans, so a scan behind a confirmation dialog cannot navigate
 * the page away underneath it. Handlers registered inside that modal (they
 * see its scope through `ScanScopeContext`) and `dialog`-layer handlers
 * enabled after the barrier went up are above it.
 *
 * Keys the hub swallows: the terminator of a scan, and — while a burst is
 * running and no text field has focus — Space, Enter, Tab and the Ctrl
 * separator chords. Those are the keys that make a focused button, table
 * row or focus trap do something; letters and digits are left alone
 * because nothing listens for them.
 *
 * Text fields: keys typed into a field belong to the field and the hub
 * ignores them, except for fields that opt in with `data-scan-field`:
 *   - `data-scan-field` (or `="route"`): a scan typed into the field is
 *     taken back out and delivered to the handlers like any other scan.
 *   - `data-scan-field="text"`: the scan stays in the field, but as the
 *     scanner sent it rather than as the host keyboard layout typed it.
 *
 * What counts as a scan: a burst (every gap within `maxGapMs`) ended by
 * Enter or Tab that is either clearly machine-fast (mean gap at most half
 * of `maxGapMs`, two characters or more — a quantity barcode can be that
 * short) or, with no field focused, at least four characters long. Inside
 * a field only the machine-fast rule applies, so quick human typing
 * followed by Enter is never mistaken for a scan.
 */
import {
  ctrlSeparator,
  DEFAULT_MAX_GAP_MS,
  DEFAULT_MIN_LENGTH,
  WedgeBuffer,
  type DecodeMode,
  type WedgeKey,
} from "@/components/scanner/keyboardWedge";

export type ScanLayer = "global" | "page" | "panel" | "dialog";

/** How a scan reached the hub: typed by a scanner in keyboard mode, read
 *  from a serial link, or handed in by something else (camera, tests). */
export type ScanSource = "keyboard" | "serial" | "other";

/** Return "pass" (synchronously) to hand the scan to the next handler. A
 *  returned promise is awaited before the next scan is delivered. */
export type ScanHandler = (code: string) => unknown;

/** What happened to a scan, for the header indicator and diagnostics. */
export type ScanEvent = {
  code: string;
  at: number;
  source: ScanSource;
  /** The layer that took it; "blocked" behind a dialog; "none" if nobody listens. */
  takenBy: ScanLayer | "blocked" | "none";
};

/** One keydown as the hub saw it (the scanner test page). */
export type KeyTap = WedgeKey & { inField: boolean };

const LAYER_RANK: Record<ScanLayer, number> = { global: 0, page: 1, panel: 2, dialog: 3 };

const FAST_MIN_LENGTH = 2;
// Longer than `resolve.ts`'s whole retry schedule, so a rate-limited lookup
// is still the scan in hand when the next one is delivered.
const HANDLER_TIMEOUT_MS = 15_000;
// Keys that must already be in the burst before Space / Enter / Tab are
// kept from the page: one key followed by Enter is a person, not a reader.
const SWALLOW_MIN_PENDING = 2;

const MAX_GAP_KEY = "scanner:maxGapMs";
const DECODE_KEY = "scanner:decode";

type Entry = { id: number; layer: ScanLayer; seq: number; scope: number | null; get: () => ScanHandler };
type Barrier = { id: number; seq: number };
type FieldSnapshot = {
  el: HTMLInputElement | HTMLTextAreaElement;
  value: string;
  start: number;
  end: number;
};

let seq = 0;
let entries: Entry[] = [];
let barriers: Barrier[] = [];
let observers: Array<(e: ScanEvent) => void> = [];
let keyTaps: Array<(k: KeyTap) => void> = [];
let queue: Array<{ code: string; source: ScanSource }> = [];
let draining = false;
let generation = 0;
let attached = false;
let maxGapMs = DEFAULT_MAX_GAP_MS;
let decodeMode: DecodeMode = "physical";
let buffer = makeBuffer();
let snapshot: FieldSnapshot | null = null;
/** When the last scan's terminator arrived; a reader set to CR+LF sends a second one. */
let scanEndedAt = -Infinity;
const swallowKeyup = new Set<string>();

// ---------------------------------------------------------------------------
// Settings (per browser)

export type ScannerSettings = { maxGapMs: number; decode: DecodeMode };

export function readScannerSettings(): ScannerSettings {
  let maxGapMs = DEFAULT_MAX_GAP_MS;
  let decode: DecodeMode = "physical";
  try {
    const gap = Number(localStorage.getItem(MAX_GAP_KEY));
    if (Number.isFinite(gap) && gap >= 20 && gap <= 500) maxGapMs = gap;
    if (localStorage.getItem(DECODE_KEY) === "typed") decode = "typed";
  } catch {
    /* private mode: defaults */
  }
  return { maxGapMs, decode };
}

export function writeScannerSettings(next: Partial<ScannerSettings>): void {
  try {
    if (next.maxGapMs !== undefined) localStorage.setItem(MAX_GAP_KEY, String(next.maxGapMs));
    if (next.decode !== undefined) localStorage.setItem(DECODE_KEY, next.decode);
  } catch {
    /* private mode: the choice just isn't remembered */
  }
  buffer = makeBuffer();
}

function makeBuffer(): WedgeBuffer {
  const settings = readScannerSettings();
  maxGapMs = settings.maxGapMs;
  decodeMode = settings.decode;
  // The buffer returns every terminated burst; `isScan` decides.
  return new WedgeBuffer(maxGapMs, 1, settings.decode);
}

/** Whether a terminated burst is a scan. Call right after `buffer.push`. */
function isScan(code: string, inField: boolean): boolean {
  if (code.length >= FAST_MIN_LENGTH && buffer.meanGapMs <= maxGapMs / 2) return true;
  return !inField && code.length >= DEFAULT_MIN_LENGTH;
}

// ---------------------------------------------------------------------------
// Registration

export function registerScanHandler(
  get: () => ScanHandler,
  layer: ScanLayer,
  scope: number | null = null,
): () => void {
  attach();
  const entry: Entry = { id: ++seq, layer, seq, scope, get };
  entries = [...entries, entry];
  return () => {
    entries = entries.filter(e => e !== entry);
  };
}

/** Reserve a scope id for a modal before its barrier goes up, so handlers
 *  rendered inside it (whose effects run first) can name it. */
export function reserveScanScope(): number {
  return ++seq;
}

/** Raise the barrier of a reserved scope. */
export function raiseScanBarrier(scope: number): () => void {
  attach();
  const barrier: Barrier = { id: scope, seq: ++seq };
  barriers = [...barriers, barrier];
  return () => {
    barriers = barriers.filter(b => b !== barrier);
  };
}

export function subscribeScans(fn: (e: ScanEvent) => void): () => void {
  attach();
  observers = [...observers, fn];
  return () => {
    observers = observers.filter(o => o !== fn);
  };
}

/** See every keydown before the hub decides anything about it. */
export function subscribeKeys(fn: (k: KeyTap) => void): () => void {
  attach();
  keyTaps = [...keyTaps, fn];
  return () => {
    keyTaps = keyTaps.filter(t => t !== fn);
  };
}

/** True while an open dialog keeps scans from the page behind it. */
export function scanBarrierRaised(): boolean {
  return barriers.length > 0;
}

/** Handlers that may take a scan right now, best first. */
function candidates(): { list: Entry[]; blocked: boolean } {
  const top = barriers.length ? barriers.reduce((a, b) => (b.seq > a.seq ? b : a)) : null;
  const open = top
    ? entries.filter(e => e.scope === top.id || (e.scope === null && e.layer === "dialog" && e.seq > top.seq))
    : entries;
  const list = [...open].sort((a, b) => LAYER_RANK[b.layer] - LAYER_RANK[a.layer] || b.seq - a.seq);
  return { list, blocked: top !== null && list.length === 0 };
}

// ---------------------------------------------------------------------------
// Delivery

/** Deliver a scan as if the reader had typed it (serial link, camera,
 *  paste, tests). */
export function dispatchScan(code: string, source: ScanSource = "other"): void {
  queue.push({ code, source });
  void drain();
}

async function drain(): Promise<void> {
  if (draining) return;
  draining = true;
  const mine = generation;
  try {
    while (queue.length) {
      const next = queue.shift() as { code: string; source: ScanSource };
      await deliver(next.code, next.source);
      // Let React commit what the handler changed before the next scan
      // reads the page's state.
      await new Promise(resolve => setTimeout(resolve, 0));
      // The hub was reset while this scan was in flight (tests).
      if (mine !== generation) return;
    }
  } finally {
    if (mine === generation) draining = false;
  }
}

async function deliver(code: string, source: ScanSource): Promise<void> {
  const { list, blocked } = candidates();
  let takenBy: ScanEvent["takenBy"] = blocked ? "blocked" : "none";
  for (const entry of list) {
    let result: unknown;
    try {
      result = entry.get()(code);
    } catch (err) {
      console.error("scan handler failed", err);
      takenBy = entry.layer;
      break;
    }
    if (result === "pass") continue;
    takenBy = entry.layer;
    if (isThenable(result)) await settle(result);
    break;
  }
  const event: ScanEvent = { code, at: Date.now(), source, takenBy };
  for (const observer of observers) {
    try {
      observer(event);
    } catch (err) {
      console.error("scan observer failed", err);
    }
  }
}

function isThenable(value: unknown): value is PromiseLike<unknown> {
  return typeof value === "object" && value !== null && typeof (value as { then?: unknown }).then === "function";
}

/** Wait for a handler, but never let a stuck one hold the queue for good. */
function settle(work: PromiseLike<unknown>): Promise<void> {
  return new Promise(resolve => {
    const timer = setTimeout(resolve, HANDLER_TIMEOUT_MS);
    const done = () => {
      clearTimeout(timer);
      resolve();
    };
    Promise.resolve(work).then(done, err => {
      console.error("scan handler rejected", err);
      done();
    });
  });
}

// ---------------------------------------------------------------------------
// Keyboard

const NON_TEXT_INPUTS = new Set([
  "button",
  "checkbox",
  "color",
  "file",
  "image",
  "radio",
  "range",
  "reset",
  "submit",
]);

/** A target whose keys are text the user is entering. */
function isTextEntry(target: EventTarget | null): target is HTMLElement {
  if (!(target instanceof HTMLElement)) return false;
  if (target instanceof HTMLInputElement) return !NON_TEXT_INPUTS.has(target.type);
  return target instanceof HTMLTextAreaElement || target instanceof HTMLSelectElement || target.isContentEditable;
}

function scanFieldMode(target: HTMLElement): "route" | "text" | null {
  if (!(target instanceof HTMLInputElement || target instanceof HTMLTextAreaElement)) return null;
  const mode = target.getAttribute("data-scan-field");
  if (mode === null) return null;
  return mode === "text" ? "text" : "route";
}

function setFieldValue(el: HTMLInputElement | HTMLTextAreaElement, value: string, caret: number): void {
  const proto = el instanceof HTMLTextAreaElement ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
  // React tracks the value through the instance property; the prototype
  // setter plus an `input` event is what makes a controlled field notice.
  Object.getOwnPropertyDescriptor(proto, "value")?.set?.call(el, value);
  el.dispatchEvent(new Event("input", { bubbles: true }));
  try {
    el.setSelectionRange(caret, caret);
  } catch {
    /* input types without a selection (email, number) */
  }
}

/** Input types a scan can be put into as text. */
const TYPEABLE_INPUTS = new Set(["text", "search", "tel", "url", "email"]);

/** The text field that has the cursor, and what it wants done with a scan:
 *  "route" (hand it to the handlers), "text" (keep it, as text), or
 *  "plain" for a field that knows nothing about scans. Null when the focus
 *  is not in a field a scan could be typed into. */
export function focusedField(): { el: HTMLInputElement | HTMLTextAreaElement; mode: "route" | "text" | "plain" } | null {
  const el = typeof document === "undefined" ? null : document.activeElement;
  if (el instanceof HTMLInputElement) {
    if (!TYPEABLE_INPUTS.has(el.type) || el.readOnly || el.disabled) return null;
  } else if (el instanceof HTMLTextAreaElement) {
    if (el.readOnly || el.disabled) return null;
  } else {
    return null;
  }
  return { el, mode: scanFieldMode(el) ?? "plain" };
}

/** Put text into a field at the cursor (replacing the selection), so that
 *  a controlled React field notices. */
export function typeIntoField(el: HTMLInputElement | HTMLTextAreaElement, text: string): void {
  const start = el.selectionStart ?? el.value.length;
  const end = el.selectionEnd ?? el.value.length;
  setFieldValue(el, el.value.slice(0, start) + text + el.value.slice(end), start + text.length);
}

function swallow(e: KeyboardEvent): void {
  e.preventDefault();
  e.stopImmediatePropagation();
}

const MODIFIER_KEYS = new Set(["Shift", "Control", "Alt", "AltGraph", "Meta"]);

function isTerminator(e: KeyboardEvent): boolean {
  // Ctrl+J is how a keyboard-mode reader sends a bare line feed.
  return e.key === "Enter" || e.key === "Tab" || (e.ctrlKey && e.code === "KeyJ");
}

function onKeyDown(e: KeyboardEvent): void {
  // Auto-repeat is a held key, never a reader.
  if (e.repeat) return;
  // An IME composition is a person typing. A dead key also composes (on a
  // Czech layout the reader's `=` is one), but its physical key still says
  // what the reader sent, so those keys are kept.
  if (e.isComposing && (decodeMode === "typed" || !e.code)) return;
  const time = e.timeStamp || performance.now();
  // The second half of a CR+LF or Tab+Enter suffix: part of the scan that
  // just ended, never a key press for whatever is focused now.
  if (isTerminator(e) && time - scanEndedAt <= maxGapMs) {
    swallow(e);
    return;
  }
  // Any other key is new input: the next Enter ends the next scan. (A bare
  // modifier is not: Ctrl goes down before the J of a line feed.)
  if (!MODIFIER_KEYS.has(e.key)) scanEndedAt = -Infinity;
  const key = { key: e.key, code: e.code, shiftKey: e.shiftKey, ctrlKey: e.ctrlKey, altKey: e.altKey, time };
  if (keyTaps.length) {
    const tap: KeyTap = { ...key, inField: isTextEntry(e.target) };
    for (const fn of keyTaps) fn(tap);
  }

  if (isTextEntry(e.target)) {
    const mode = scanFieldMode(e.target);
    if (mode === null) return;
    const field = e.target as HTMLInputElement | HTMLTextAreaElement;
    const running = buffer.continues(time);
    if (!running || snapshot?.el !== field) {
      snapshot = {
        el: field,
        value: field.value,
        start: field.selectionStart ?? field.value.length,
        end: field.selectionEnd ?? field.value.length,
      };
    }
    const code = buffer.push(key);
    if (code === null) {
      // Ctrl+D would otherwise open the bookmark dialog mid-scan.
      if (running && ctrlSeparator(e)) e.preventDefault();
      return;
    }
    const taken = snapshot;
    snapshot = null;
    if (!isScan(code, true)) return;
    scanEndedAt = time;
    if (mode === "route") {
      swallow(e);
      setFieldValue(field, taken.value, taken.start);
      dispatchScan(code, "keyboard");
      return;
    }
    // "text": keep the scan in the field, as the reader sent it. The
    // terminator is left alone so Enter still submits and Tab still moves on.
    const text = taken.value.slice(0, taken.start) + code + taken.value.slice(taken.end);
    if (text !== field.value) setFieldValue(field, text, taken.start + code.length);
    return;
  }

  snapshot = null;
  const before = buffer.continues(time) ? buffer.pending : 0;
  const code = buffer.push(key);
  if (code !== null && isScan(code, false)) {
    scanEndedAt = time;
    swallow(e);
    dispatchScan(code, "keyboard");
    return;
  }
  if (before < SWALLOW_MIN_PENDING) return;
  if (e.key === "Enter" || e.key === "Tab" || e.key === " " || ctrlSeparator(e)) {
    swallow(e);
    // A button is activated by Space on keyup.
    if (e.key === " ") swallowKeyup.add(e.code);
  }
}

function onKeyUp(e: KeyboardEvent): void {
  if (swallowKeyup.delete(e.code)) swallow(e);
}

/** A keyup that went to another window must not cost the next real Space. */
function onBlur(): void {
  swallowKeyup.clear();
}

function attach(): void {
  if (attached || typeof window === "undefined") return;
  attached = true;
  window.addEventListener("keydown", onKeyDown, true);
  window.addEventListener("keyup", onKeyUp, true);
  window.addEventListener("blur", onBlur);
}

/** Test helper: forget every handler, barrier and pending scan. */
export function resetScanHub(): void {
  if (attached) {
    window.removeEventListener("keydown", onKeyDown, true);
    window.removeEventListener("keyup", onKeyUp, true);
    window.removeEventListener("blur", onBlur);
  }
  attached = false;
  entries = [];
  barriers = [];
  observers = [];
  keyTaps = [];
  queue = [];
  draining = false;
  generation += 1;
  snapshot = null;
  scanEndedAt = -Infinity;
  swallowKeyup.clear();
  buffer = makeBuffer();
}
