# Scanner

Audience: engineer

The barcode scanner pipeline: dispatcher (`Scanner.tsx`), the two backends
(ZXing-wasm and Scandit), the bag-code parser (`bagCode.ts`), and the
SHA-256 signature that's the only stable correlation key for re-scanned
bags. The signature itself is a CLAUDE.md hard invariant; this page
covers the FE side.

## Dispatcher

`web/src/components/scanner/Scanner.tsx`. Reads the workspace's chosen
scanner backend from `/api/workspaces/current` and lazy-mounts only the
chosen decoder. Each backend pulls a multi-MB wasm blob, so splitting
them keeps the SPA shell small.

```tsx
// web/src/components/scanner/Scanner.tsx:43-93
const { data: ws, isLoading } = useQuery({
  queryKey: useWsKey("ws", "current"),
  queryFn: () => api.get<WsScanner>("/workspaces/current"),
});
// …
if (ws.scanner === "scandit") {
  if (!ws.has_scanner_license_key) {
    return <ScanditPlaceholder />;       // settings nudge
  }
  return <ScanditScannerWithKey … />;
}
return <ZxingScanner … />;
```

Both backends conform to the same `Props` shape so call sites
(`MpnLookup`, `ScanImport`) don't change (`Scanner.tsx:25-35`).

```ts
// web/src/components/scanner/Scanner.tsx:20-23
export type ScanResult = { data: string; symbology: string };
const LICENSED_SYMBOLOGIES = ["Code128", "Code39", "QR", "DataMatrix", "PDF417"] as const;
export type LicensedSymbology = (typeof LICENSED_SYMBOLOGIES)[number];
```

`symbologies?` restricts the recognizer — useful when a page only wants
the 2D Data Matrix on a distributor bag (the 1D Code128 alongside carries
single unstructured fields that decode to junk MPNs)
(`Scanner.tsx:27-34`).

### Scandit license key handling

The license key is workspace-scoped and never echoes through the regular
`/workspaces/current` shape. `ScanditScannerWithKey`
(`Scanner.tsx:101-130`) fetches it from a dedicated endpoint
`/workspaces/current/scanner-license-key` so the key stays scoped to
the scanner mount:

```tsx
// web/src/components/scanner/Scanner.tsx:110-113
const { data, isLoading, error } = useQuery({
  queryKey: useWsKey("ws", "scanner", "license-key"),
  queryFn: () => api.get<{ license_key: string }>("/workspaces/current/scanner-license-key"),
});
```

## ZxingScanner

`web/src/components/scanner/ZxingScanner.tsx`. Default backend so workspaces
without a Scandit license still get a working `/parts/scan*` flow.

### Decoder loop

```
<video>  ← getUserMedia
  │
  ▼ requestAnimationFrame loop, throttled to ~6 Hz (SCAN_PERIOD_MS = 160)
offscreen <canvas>.drawImage(video, srcRect…) → ctx.getImageData
  │
  ▼
readBarcodes(imageData, { formats: [...] })
  │
  ▼ debounced 1.2s against the previous payload (DUPLICATE_WINDOW_MS)
onScan({ data, symbology })
```

Schematic at `ZxingScanner.tsx:9-23`. The video preview is rendered by us
(not by the wasm SDK) because we need pixel access to the current frame
anyway and a visible preview is what makes hand-aiming feasible
(`ZxingScanner.tsx:22-23`).

### Wasm load

`prepareZXingModule` is called with a `locateFile` override that points
at `/zxing/zxing_reader.wasm` (copied there by
`scripts/copy-zxing-wasm.mjs` as a prebuild step) instead of the default
jsDelivr CDN URL (`ZxingScanner.tsx:185-191`). Idempotent across
renders — `zxing-wasm` caches the module promise internally.

### Camera + zoom UX

Phones expose multiple cameras + per-track hardware zoom; PC webcams
usually expose neither. The component handles both
(`ZxingScanner.tsx:25-37`):

- Picker visible whenever `enumerateDevices()` returns >1 video input,
  cached in localStorage under `scanner.deviceId`
  (`ZxingScanner.tsx:60`, `:392-398`).
- Zoom slider is **always** visible whenever the camera is up. If
  `track.getCapabilities().zoom` reports a range, drives the hardware
  via `applyConstraints({ advanced: [{ zoom }] })` (`ZxingScanner.tsx:381-389`).
  Otherwise crops the source rect in software ("digital zoom"), capped
  at 4× — past that the decoder is fed visibly-pixelated input
  (`ZxingScanner.tsx:99-101`).
- In digital mode the preview gets a CSS `scale()` so the user sees
  the same crop the decoder sees (`ZxingScanner.tsx:401-403`).

### Closure-staleness pattern

`onScan` and `symbologies` flow through refs so a parent re-render with
fresh closures doesn't tear down the camera (FE CRIT-2 / MED-9):

```ts
// web/src/components/scanner/ZxingScanner.tsx:126-129
const onScanRef = useRef(onScan);
useEffect(() => { onScanRef.current = onScan; }, [onScan]);
const symbologiesRef = useRef(symbologies);
useEffect(() => { symbologiesRef.current = symbologies; }, [symbologies]);
```

The decoder loop reads `onScanRef.current(...)` at hit time
(`ZxingScanner.tsx:312`). Without this, every parent re-render restarted
the camera and reloaded the wasm — visible camera stutter or full
soft-lock under any state churn.

The dep array on the camera effect is intentionally
`[deviceId, retryToken]` only (`ZxingScanner.tsx:373`).

### Error UX

DOMException names map to user-friendly states (`ZxingScanner.tsx:324-353`):

- `NotAllowedError` / `PermissionDeniedError` → permission panel with
  "Try again" button that bumps `retryToken` to re-prompt without a full
  reload.
- `NotFoundError` / `DevicesNotFoundError` → "No camera was found".
- `NotReadableError` / `TrackStartError` → "Camera is in use by another
  app" + same retry affordance.
- Anything else → raw message.

`OverconstrainedError` triggered by a stale saved `deviceId` falls back
to the default camera and clears the preference
(`ZxingScanner.tsx:206-216`).

### Audible + haptic feedback

`scanFeedback()` at `ZxingScanner.tsx:67-97` — short 880Hz square
WebAudio tone with an 80ms exponential decay envelope, plus a 50ms
`navigator.vibrate(50)`. Both are best-effort. A single `AudioContext`
is reused across beeps because Chrome caps the count per tab
(`ZxingScanner.tsx:74-76`). Scandit's SDK does feedback for free; with
the open-source decoder we wire it ourselves.

## ScanditScanner

`web/src/components/scanner/ScanditScanner.tsx`. Opt-in commercial
backend. Workspaces without a license key see the placeholder rendered
by the dispatcher instead of mounting this component, so the SDK is
never called without a key (`ScanditScanner.tsx:20-22`).

The license is bound to specific origins by Scandit; the SDK rejects
domains the key wasn't provisioned for.

Same closure-staleness ref pattern as ZXing
(`ScanditScanner.tsx:51-54`):

```ts
// web/src/components/scanner/ScanditScanner.tsx:51-54
const onScanRef = useRef(onScan);
useEffect(() => { onScanRef.current = onScan; }, [onScan]);
const symbologiesRef = useRef(symbologies);
useEffect(() => { symbologiesRef.current = symbologies; }, [symbologies]);
```

Init flow (`ScanditScanner.tsx:56-126`):

1. `DataCaptureContext.forLicenseKey(licenseKey, { libraryLocation: "/scandit/" })`
   — same self-hosted-wasm pattern as ZXing.
2. `Camera.pickBestGuess()` → `setMirrorImageEnabled(false)` →
   `ctx.setFrameSource(camera)`.
3. Build `BarcodeCaptureSettings`, enable the requested symbologies via
   `Symbology[key]` (`ScanditScanner.tsx:88-97`).
4. `BarcodeCapture.forContext(...).addListener({ didScan: (_, session) => onScanRef.current(session.newlyRecognizedBarcode) })`
   (`ScanditScanner.tsx:98-106`).
5. Mount `DataCaptureView` + overlay.
6. `camera.switchToDesiredState(FrameSourceState.On)`.

The init effect's only dep is `[licenseKey]` (`ScanditScanner.tsx:135`).
Failures during init bubble to Sentry so ops sees recurring init
failures (license expiry, libraryLocation misconfig, etc.) without
depending on someone watching the browser console
(`ScanditScanner.tsx:115-122`).

### Symbology change requires remount

`symbologies` is read at SDK-init time only (`ScanditScanner.tsx:84-97`).
A parent that needs to change which symbologies are decoded must remount
the component (key it by symbologies). No caller does this today.

## Hand scanners (keyboard wedge)

A USB / Bluetooth hand scanner in keyboard mode is a keyboard: it types the
code and presses Enter. The same scanner in serial mode is read directly
(see [Serial link](#serial-link--libscanserialscannerts-libscanseriallinkts)).
Three modules handle the keyboard; the user-facing page is
[`docs/user/hand-scanner.md`](../user/hand-scanner.md).

### Decoding — `components/scanner/keyboardWedge.ts`

`WedgeBuffer` collects a burst: keys at most `maxGapMs` apart (default 80,
`DEFAULT_MAX_GAP_MS`), ended by Enter or Tab. A longer gap starts a new
buffer.

Printable characters are decoded from the PHYSICAL key (`KeyboardEvent.code`
+ Shift) through a US table (`usCharacter`, `decodeKey`), not from `key`. A
scanner sends the keys a US keyboard would need, and the host layout then
turns them into something else: on Czech QWERTZ the digit row types
`+ěščřžýáíé`, Y and Z swap, and `=` is a dead key. Reading `code` makes the
host layout, Caps Lock and dead keys irrelevant. `key` is the fallback when
`code` is empty or unknown, and is used as typed while AltGr is held. The
`"typed"` decode mode reads `key` throughout, for a scanner configured for
the host's own layout.

DataMatrix separators arrive as Ctrl chords (Ctrl+^ / Ctrl+6 = RS, Ctrl+] =
GS, Ctrl+D = EOT; also recognised by `code`) or as an Alt+numpad code
(Alt+029). Both are mapped back, so `bagSignature()` hashes the same bytes
the camera decoder produces.

### The scan hub — `lib/scan/hub.ts`

One capture-phase listener on `window` for the whole app. It turns bursts
into scans and hands each to exactly one handler.

- **Layers.** Handlers register with `useScanHandler(handler, { layer, enabled })`
  (`lib/scan/useScanHandler.ts`) in `global < page < panel < dialog`. The
  highest layer wins; inside a layer, the handler enabled last. A handler
  that returns `"pass"` synchronously hands the scan on. `useKeyboardWedge`
  is the `panel`-layer wrapper the box pages and Scan-to-import use.
- **One at a time.** The hub awaits an async handler (15 s cap) and yields a
  macrotask before the next scan, so a scanner in continuous mode cannot
  race two scans through one page's state. A handler must RETURN its
  promise for that to hold (`ScanPanel` does; `void handle(…)` would not).
- **Barriers.** `Modal` calls `useScanBarrier(open)`. While a modal is open,
  only handlers rendered inside it (they read its scope from
  `ScanScopeContext`) and `dialog`-layer handlers enabled after it opened
  receive scans; otherwise the scan is reported as `blocked`.
- **What counts as a scan** (`isScan`): a terminated burst that is machine
  fast (mean gap at most half of `maxGapMs`, two characters or more), or,
  with no text field focused, at least four characters long.
- **Keys swallowed.** The terminator of a scan; a second terminator right
  behind it (a CR+LF or Tab+Enter suffix; LF arrives as Ctrl+J); and, with
  no text field focused and at least two keys already in the burst: Space,
  Enter, Tab (and Space's keyup) and the separator chords. Those are what a
  focused button, `DataTable` row or the modal focus trap react to. One key
  followed by Enter is a person and is left alone. Auto-repeat is ignored.
  A composing key (the one after a dead key) is read by its physical key.
- **Text fields.** Keys typed into a field belong to the field, unless it
  opts in: `data-scan-field` takes the scan back out of the field (value
  restored through the native setter plus an `input` event) and delivers it
  to the handlers; `data-scan-field="text"` keeps it in the field but
  replaces what the host layout typed with what the scanner sent.
- **Settings** per browser (`readScannerSettings` / `writeScannerSettings`):
  `scanner:maxGapMs`, `scanner:decode`.

### Serial link — `lib/scan/serialScanner.ts`, `lib/scan/serialLink.ts`

A scanner in Bluetooth serial (SPP) mode, or on a USB virtual COM port, is
read through the Web Serial API (Chromium only) and its scans go into the
hub through `dispatchScan(code, "serial")`. Nothing downstream knows the
difference: handlers, layers and barriers are the hub's. `ScanEvent.source`
says how a scan arrived (`keyboard` / `serial` / `other`).

A serial scan has no cursor, so `lib/scan/untyped.ts::deliverUntypedScan`
gives it the manners of a typed one: with a `data-scan-field="text"` field
focused the scan goes into the field and its form is submitted (the Enter
a keyboard-mode scanner sends); with any other text field focused it is
put in at the cursor, nothing submitted; with no field, or a
`data-scan-field` one, it goes to the handlers. A stockManager label URL
or a distributor bag label always goes to the handlers.

- **`SerialScanner`** owns one port: open, read, cut the text into scans
  (`ScanFramer`: a scan ends at CR or LF; text with no line end is
  delivered after 250 ms of silence), and after a lost link close the port
  and retry until it answers. Two facts found on a Tera 8300 Pro are built
  in and tested: after the link is lost the port still counts as open and
  must be closed before `open()` works again, and a lost link does not
  always fail `read()`, so `port.connected` is polled too. Retries run
  every 3 s (each one makes the computer page the scanner), every 15 s
  once it has been gone ten minutes with no app tab visible. A link counts
  as one only after it held for 5 s or delivered a scan; a port that opens
  and drops at once stays on the retry schedule. One instance is one use.
- **`serialLink`** is the app-wide singleton, started by `useGlobalScan`.
  A port can be open in one tab only, so tabs agree on a holder through a
  Web Lock (`stockmgr:serial-scanner`); the tab where the user clicks
  **Connect scanner** takes the lock with `steal`, because only it holds
  the port the user picked. Other tabs wait in the lock queue and reopen
  the granted port (`getPorts()`) when the holder closes; picking a port
  forgets the ones granted before, so there is one to reopen. While the
  browser lists no port at all (a USB scanner unplugged) the holder waits
  and looks again; it does not switch the link off. A scan goes to the tab
  the user used last: tabs report focus on a `BroadcastChannel` of the
  same name, the holder offers the scan (`scan`), the target claims it
  (`claim`) and acts only on the holder's `go`. With no claim within
  400 ms the holder handles the scan itself, and a later claim gets no
  `go`, so a scan is never handled twice. Status reports carry the time
  their holder took the lock, and a tab ignores an older holder once a
  newer one has spoken. A visible tab that is
  not the holder posts a `tick` every 3 s; the holder does its overdue
  retry and link check on it, because a hidden tab's timers run late.
- "Connected" is remembered per browser (`localStorage` `scanner:serial`);
  the port permission itself is the browser's, per origin.
- The types of Web Serial are declared locally (`SerialPortLike`,
  `SerialLike`): TypeScript's DOM library has none.
- `Permissions-Policy` in `deploy/` does not name `serial`, so the default
  (same origin) applies. Listing `serial=()` there would switch this off.

The card on `/settings/scanner` (`components/scanner/SerialLinkCard.tsx`)
connects and disconnects, and draws the mode-switch codes of the Tera
scanners as Code 128 from their command text (`TestCode`); no barcode
image is stored in the repo.

### The default action — `components/scanner/GlobalScan.tsx`, `lib/scan/resolve.ts`

`useGlobalScan()` is mounted once in `AppShell` at the `global` layer.
`resolveScan(raw)` classifies the text (label URL, bag label, plain text),
computes the bag signature, and asks `GET /api/scan/resolve`
([API](../api/codes.md#scan-lookup)); the answer is mapped to a route with
`lib/scan/paths.ts::DETAIL_PATH` (shared with `/c/:code`). Unknown scans
get a toast with **Search** (opens the command palette with the text) and
**Add part** (`/parts/scan-import` with `state.queuedScan`). A 429 is
retried, not dropped (8.5 s of back-off in all, under the hub's cap). After
the lookup the handler checks again: a dialog that opened meanwhile blocks
the navigation, and a user who has moved to another page is not pulled
back. It then holds the queue for 300 ms so the opened page's own handler
is mounted before the next scan. `ScannerMenu` (top bar) shows
`lib/scan/history.ts`. The command palette debounces its search for longer
than the scanner's key gap, so a label scanned into it is taken back out
before any of it is sent to `/api/search`.

### Receive — `routes/storage/Receive.tsx`

`/receive` registers a `page`-layer handler, so it takes scans ahead of the
default action. It asks `resolveScan` what the scan names and does one of
three things: a `storage_location` opens `/storage/{id}/intake`; a bag (a
known bag or part, a distributor label, a blank sticker, a sticker bound to
a lot or a part) is held; anything else is refused. Held bags
(`boxScan/heldScans.ts`, at most 30) travel in the router state as
`{ heldScans }`: a sticker as its code, a label as its raw text. Nothing is
written to the server from this page. The list is kept in `sessionStorage`
(`receive:held`, raw label text included, like the intake draft) until a box
takes it.

Before it navigates, the handler loads the box into the query cache the
storage layout reads (`["ws", id, "storage", boxId]`). The layout renders
only "Loading…" until it has the box, so without this a bag scanned right
after the box found no intake handler mounted and went to the default
action. The hub holds the next scan while the handler awaits.

`boxScan/useHeldReplay.ts` (used by `BoxIntake`) validates that state,
clears it from the history entry first (a reload must not add the bags
twice), then feeds each bag to the page's own `onBag` / `onSticker`. While
it runs, `replaying` keeps a plain-text bag from being read as the answer to
a follow-up question an earlier one raised.

A blank sticker scanned right after a saved bag can be bound to that bag's
lot (`boxScan/stickerBind.ts::bindTargetFor`, `POST /api/codes/{code}/assign`).
It is a button, not automatic: a binding is permanent. The bag is the row
recorded as `afterRowId` when the sticker was scanned, looked up by id, so
removing or undoing a row never moves the offer to an older bag. The
sticker's follow-up prompt is withdrawn before the request is sent, so a
bag scanned meanwhile is a new bag. The bag's row keeps the
code as `boundCode`, which is displayed and matched on a re-scan but never
sent with a save (intake refuses a code together with a signature).

### Diagnostics — `routes/settings/Scanner.tsx`

`/settings/scanner` records raw keys through `subscribeKeys` and judges the
last burst with `lib/scan/diagnose.ts::reportBurst`: layout effect,
terminator, separators, timing against the limit. The three on-screen test
codes are drawn by the zxing-wasm writer (`components/scanner/TestCode.tsx`;
`scripts/copy-zxing-wasm.mjs` serves its wasm from `/zxing/`). A scan from
the serial link has no keys; the page shows it with `reportSerialScan`.

### Tests

`keyboardWedge.test.ts` (decoding, Czech-layout signature parity),
`lib/scan/__dom__/hub.dom.test.tsx`, `lib/scan/resolve.test.ts`,
`lib/scan/diagnose.test.ts`, `components/scanner/__dom__/GlobalScan.dom.test.tsx`,
`lib/scan/__dom__/untyped.dom.test.tsx`,
`lib/scan/serialScanner.test.ts` and `lib/scan/__dom__/serialLink.dom.test.ts`
(against `lib/scan/__fixtures__/fakeSerial.ts`; the second tab is played by
the test on a fake channel and a fake lock),
`components/scanner/__dom__/SerialLinkCard.dom.test.tsx`,
`routes/storage/__dom__/Receive.dom.test.tsx`,
`routes/storage/boxScan/__dom__/BoxIntakeReceive.dom.test.tsx`.
`e2e/serial-link.spec.ts` runs the serial link in several real tabs (real
Web Locks and BroadcastChannel, a stand-in for `navigator.serial`).
`e2e/scanner-hub.spec.ts` drives a real browser through the DevTools
protocol so `code` and the typed character can differ, as they do on a
Czech host.

## `bagCode.ts` — parser for Mouser / DigiKey 2D bags

`web/src/lib/bagCode.ts`. The 2D Data Matrix codes printed on component
bags follow MIL-STD-130N / ANSI MH10.8.2: `[)>` header + separator-delimited
records, each prefixed with a Data Identifier code
(`bagCode.ts:1-31`).

Supported DIs (`bagCode.ts:5-16`):

| DI | Field |
|---|---|
| `1P` | Manufacturer part number (the field we actually want) |
| `30P` | Alternate manufacturer P/N (DigiKey) |
| `P` | Distributor part number |
| `Q` | Quantity |
| `1V` | Manufacturer name |
| `10D` / `9D` | Date code (YYWW) |
| `1T` | Lot / batch |
| `1S` | Serial number |
| `K` | Customer reference |
| `1K` | Purchase order number |
| `14K` | Line item |
| `11K` | Invoice ref |

`4L`, `13Z`, `T` are recognized but not surfaced (`bagCode.ts:253-256`).

### Three-pass parse

`parseBagCode(raw)` (`bagCode.ts:189-265`):

1. **Split on real or substitute separators**
   (`SEPARATOR_RE = /\{GS\}|<FNC1>|[\x1c\x1d\x1e\x1f\x04]/g`,
   `bagCode.ts:91`). Includes ASCII control chars (FS, GS, RS, US, EOT)
   plus the literal placeholders some libraries write.
2. **If only one chunk emerged, fall back to inline DI scanning**
   (`inlineSplit`, `bagCode.ts:142-157`) — regex-find known DI prefixes
   anchored at start-of-string or after a non-alphanumeric char.
3. **If no DI was ever found and there's no `[)>` header**, treat the
   whole input as a plain MPN (1D Code128 case)
   (`bagCode.ts:205-208`).

Why printable separators like `#`, `]`, `^` are deliberately excluded
from the splitter: they occur as legitimate content in distributor
codes (Mouser's customer-reference field commonly contains `#`, e.g.
`K#44861 A #44920`, see `bagCode.ts:84-90`). When a scanner munges the
real separators, the inline-DI fallback recovers without false splits.

### Control Picture normalisation

ZXing-wasm in HRI text mode emits the "Control Pictures" Unicode block
(U+2400..U+243F) instead of raw ASCII control bytes — a real GS
(0x1D) comes through as U+241D (`␝`) which renders as a printable
character and is invisible to `SEPARATOR_RE`. Without the fix, field
separators land inside the value half of each DI and we send an MPN
like `98266-0897␝` to the provider lookup
(`bagCode.ts:93-105`).

`normalizeControlPictures` (`bagCode.ts:106-117`) maps them back to
ASCII before any other parsing step:

```ts
// web/src/lib/bagCode.ts:106-117
function normalizeControlPictures(s: string): string {
  return s
    .replace(/␄/g, "\x04")
    .replace(/␜/g, "\x1c")
    .replace(/␝/g, "\x1d")
    .replace(/␞/g, "\x1e")
    .replace(/␟/g, "\x1f")
    .replace(/␠/g, " ");                  // U+2420 (Symbol for Space)
}
```

The space substitution matters because `customerRef` carries literal
spaces; without it the parsed field is `#44861␠A␠#44920` in the UI
(`bagCode.ts:113-116`, regression test at
`web/src/lib/bagCode.test.ts:38-45`).

### `bagSignature(raw)`

`bagCode.ts:177-187`. SHA-256 hash of the **normalised** raw bag code,
used to recognise the same physical bag scanned twice
(CLAUDE.md hard invariant — `bag_signature` on `stock_entries`):

```ts
// web/src/lib/bagCode.ts:177-187
export async function bagSignature(raw: string): Promise<string | null> {
  const normalised = normalizeControlPictures((raw ?? "").trim());
  if (!normalised) return null;
  if (!globalThis.crypto?.subtle) return null;
  const bytes = new TextEncoder().encode(normalised);
  const hash = await crypto.subtle.digest("SHA-256", bytes);
  return Array.from(new Uint8Array(hash))
    .map(b => b.toString(16).padStart(2, "0"))
    .join("");
}
```

The normalisation step before hashing is load-bearing: a code decoded
by ZXing (with U+241D etc.) hashes identically to the same code decoded
by Scandit (with raw 0x1d etc.). If you touch this file, keep the
normalisation order the same — the signature is the only stable
correlation key (CLAUDE.md hard invariant).

Returns `null` on empty input or absent `crypto.subtle` (legacy stacks)
— the caller shouldn't dedup on an empty signature, that would block
every restock (`bagCode.ts:175-181`).

The vitest setup (`web/vitest.setup.ts`) patches `globalThis.crypto`
with Node's `webcrypto` so tests of code using `crypto.subtle.digest`
run cleanly. See [testing](testing.md).

### Synthesised lot / comment helpers

`bagLotName(b)` (`bagCode.ts:62-67`) and `bagComments(b)`
(`bagCode.ts:74-81`) build human-readable strings from the parsed
fields. Lot name combines `1T` lot/batch + `10D` date code; comments
combine `K` customer ref + `1K` PO + `14K` line + `11K` invoice. Both
return `null` when the relevant fields are absent — no synthetic lot
row should be created in that case.

### Test fixtures

`web/src/lib/bagCode.test.ts` — every test corresponds to a regression
that hit users in production:

- Real Scandit-shaped input with raw control bytes (line 12)
- ZXing Control Pictures normalisation (line 23) — the U+241D regression
  that 500'd `lookup-mpn`
- Symbol-for-Space inside customerRef (line 38)
- Plain MPN with no DI / header → treated as MPN itself (line 47)

`web/src/lib/__fixtures__/bagSignatures.json` carries known-good signatures
for cross-decoder hash equivalence.
