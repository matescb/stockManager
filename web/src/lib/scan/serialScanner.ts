/**
 * A hand scanner on a serial port (Web Serial), for one port in one tab.
 *
 * A scanner in Bluetooth serial (SPP) mode, or on a USB virtual COM port,
 * sends each barcode as text followed by a carriage return. That is faster
 * than keyboard mode by orders of magnitude (a whole label arrives in one
 * packet) and the keyboard layout plays no part.
 *
 * `SerialScanner` keeps one port open for as long as it is wanted: it
 * opens, reads, and after a lost link (the scanner fell asleep or went out
 * of range) closes the port and tries again until it is back. Two things
 * here are not obvious and both were found on a real scanner:
 *   - after the link is lost the port object stays "open"; it must be
 *     closed before it can be opened again;
 *   - a lost link does not always make `read()` fail, so `port.connected`
 *     is polled as well.
 *
 * Which tab owns the port, and which tab a scan goes to, is decided one
 * level up in `serialLink.ts`.
 */

/** The parts of the Web Serial API this module uses. TypeScript's DOM
 *  library does not describe Web Serial. */
export type SerialPortLike = {
  readonly readable: ReadableStream<Uint8Array> | null;
  /** Chrome 130+; undefined elsewhere. */
  readonly connected?: boolean;
  open(options: { baudRate: number }): Promise<void>;
  close(): Promise<void>;
  /** Chrome 103+: give the permission for this port back. */
  forget?(): Promise<void>;
  getInfo?(): { usbVendorId?: number; usbProductId?: number; bluetoothServiceClassId?: string | number };
};

export type SerialLike = EventTarget & {
  requestPort(options?: object): Promise<SerialPortLike>;
  getPorts(): Promise<SerialPortLike[]>;
};

/** `navigator.serial`, or null in a browser without Web Serial. */
export function getSerial(): SerialLike | null {
  if (typeof navigator === "undefined" || !("serial" in navigator)) return null;
  return (navigator as unknown as { serial: SerialLike }).serial;
}

/** Longer than any barcode; a device that sends this much without a line
 *  end is not a scanner, and its data is dropped rather than kept. */
const MAX_PENDING_CHARS = 8192;

/** Cuts the incoming text into scans. A scan ends with CR or LF (CR+LF
 *  counts once); text left without a line end is handed over by `flush`. */
export class ScanFramer {
  private pending = "";

  push(chunk: string): string[] {
    this.pending += chunk;
    const scans: string[] = [];
    let end: number;
    while ((end = this.pending.search(/[\r\n]/)) >= 0) {
      const scan = this.pending.slice(0, end);
      this.pending = this.pending.slice(end + 1);
      if (scan) scans.push(scan);
    }
    if (this.pending.length > MAX_PENDING_CHARS) this.pending = "";
    return scans;
  }

  get hasPending(): boolean {
    return this.pending.length > 0;
  }

  /** The text waiting for a line end, for a scanner set to send none. */
  flush(): string | null {
    const scan = this.pending;
    this.pending = "";
    return scan || null;
  }
}

/** "connecting": first open in progress. "waiting": the link was lost (or
 *  never came up) and the port is retried until it answers. */
export type SerialStatus = "connecting" | "connected" | "waiting";

export type SerialScannerOptions = {
  onScan: (code: string) => void;
  onStatus?: (status: SerialStatus, error: unknown) => void;
  /** Source of `connect` / `disconnect` events (`navigator.serial`). */
  serial?: EventTarget | null;
  /** Pause before the first retry: short, because another tab may just
   *  be letting go of the port. */
  firstRetryMs?: number;
  /** Pause before every later retry. */
  retryMs?: number;
  /** Pause once the port has been unreachable for `slowAfterMs`, when
   *  `isIdle()` says nobody is looking at the app. */
  slowRetryMs?: number;
  slowAfterMs?: number;
  isIdle?: () => boolean;
  /** A scan with no line end is delivered after this much silence. */
  idleFlushMs?: number;
  watchdogMs?: number;
  /** A link that lasted at least this long, or delivered a scan, was a
   *  real connection; one that dropped sooner counts as a failed attempt. */
  stableMs?: number;
};

// Required by the API, ignored by Bluetooth serial ports.
const BAUD_RATE = 9600;
/** Read errors in a row, with nothing read in between, before the link is
 *  given up as lost even though the port still offers a stream. */
const MAX_READ_ERRORS = 3;

export class SerialScanner {
  private readonly port: SerialPortLike;
  private readonly options: Required<Omit<SerialScannerOptions, "onStatus" | "serial" | "isIdle">> &
    Pick<SerialScannerOptions, "onStatus" | "serial" | "isIdle">;
  private reader: ReadableStreamDefaultReader<Uint8Array> | null = null;
  private wanted = false;
  private stopped = false;
  private running: Promise<void> | null = null;
  private wake: (() => void) | null = null;
  /** When the current retry pause began and is due to end. */
  private pauseStartedAt = 0;
  private pauseEndsAt = 0;
  /** Whether the current link has delivered anything. */
  private gotData = false;

  constructor(port: SerialPortLike, options: SerialScannerOptions) {
    this.port = port;
    this.options = {
      firstRetryMs: 500,
      retryMs: 3000,
      slowRetryMs: 15_000,
      slowAfterMs: 10 * 60_000,
      idleFlushMs: 250,
      watchdogMs: 1000,
      stableMs: 5000,
      ...options,
    };
  }

  /** Keep the port connected. Resolves once `stop()` has closed it. One
   *  use only: after `stop()` make a new scanner. */
  start(): Promise<void> {
    if (this.stopped) return Promise.resolve();
    this.wanted = true;
    this.wake?.();
    this.running ??= this.run().finally(() => {
      this.running = null;
    });
    return this.running;
  }

  async stop(): Promise<void> {
    this.stopped = true;
    this.wanted = false;
    this.wake?.();
    await this.reader?.cancel().catch(() => undefined);
    await this.running;
  }

  /** Try the port now instead of waiting out the retry pause. With
   *  `minPausedMs`, only when the pause has lasted that long already, so a
   *  burst of calls cannot make the computer page the scanner non-stop. */
  retryNow(minPausedMs = 0): void {
    if (this.wake && Date.now() - this.pauseStartedAt >= minPausedMs) this.wake();
  }

  /** Do now whatever a timer should already have done. A browser runs the
   *  timers of a hidden tab late (after five minutes, once a minute), so
   *  a visible tab calls this for the tab that holds the port. */
  nudge(): void {
    if (this.port.connected === false) this.dropLink();
    if (this.wake && Date.now() >= this.pauseEndsAt) this.wake();
  }

  private readonly onSerialConnect = () => this.wake?.();
  private readonly onSerialDisconnect = (event: Event) => {
    if ((event.target as unknown) === this.port) this.dropLink();
  };

  private async run(): Promise<void> {
    const { serial } = this.options;
    serial?.addEventListener("connect", this.onSerialConnect);
    serial?.addEventListener("disconnect", this.onSerialDisconnect);
    let attempt = 0;
    let lostAt: number | null = null;
    try {
      this.options.onStatus?.("connecting", null);
      while (this.wanted) {
        let error: unknown = null;
        try {
          await this.openPort();
          if (!this.wanted) break;
          const openedAt = Date.now();
          this.gotData = false;
          this.options.onStatus?.("connected", null);
          await this.readUntilClosed();
          // Only a link that held counts as one. A port that opens and
          // drops at once must not restart the retry schedule each time.
          if (this.gotData || Date.now() - openedAt >= this.options.stableMs) {
            attempt = 0;
            lostAt = null;
          }
        } catch (err) {
          error = err;
        }
        // Always close: a port left open after a lost link refuses `open()`.
        await this.closePort();
        if (!this.wanted) break;
        lostAt ??= Date.now();
        this.options.onStatus?.("waiting", error);
        await this.pause(this.retryDelay(attempt, Date.now() - lostAt));
        attempt += 1;
      }
    } finally {
      serial?.removeEventListener("connect", this.onSerialConnect);
      serial?.removeEventListener("disconnect", this.onSerialDisconnect);
      await this.closePort();
    }
  }

  private retryDelay(attempt: number, lostForMs: number): number {
    if (attempt === 0) return this.options.firstRetryMs;
    // Every attempt makes the computer page the scanner for a few seconds,
    // which other Bluetooth devices can notice. Slow down once it has
    // clearly been put away and nobody is at the app.
    if (lostForMs >= this.options.slowAfterMs && this.options.isIdle?.()) return this.options.slowRetryMs;
    return this.options.retryMs;
  }

  private pause(ms: number): Promise<void> {
    return new Promise(resolve => {
      const done = () => {
        clearTimeout(timer);
        this.wake = null;
        resolve();
      };
      const timer = setTimeout(done, ms);
      this.pauseStartedAt = Date.now();
      this.pauseEndsAt = this.pauseStartedAt + ms;
      this.wake = done;
    });
  }

  private async openPort(): Promise<void> {
    if (this.port.readable) return;
    try {
      await this.port.open({ baudRate: BAUD_RATE });
    } catch (err) {
      if (!(err instanceof Error) || err.name !== "InvalidStateError") throw err;
      // Left open in a broken state: close it and open again.
      await this.closePort();
      await this.port.open({ baudRate: BAUD_RATE });
    }
  }

  private async readUntilClosed(): Promise<void> {
    const watchdog = setInterval(() => {
      if (this.port.connected === false) this.dropLink();
    }, this.options.watchdogMs);
    try {
      await this.readScans();
    } finally {
      clearInterval(watchdog);
    }
  }

  /** End the current read so `run` closes the port and reconnects. */
  private dropLink(): void {
    void this.reader?.cancel().catch(() => undefined);
  }

  private async readScans(): Promise<void> {
    const decoder = new TextDecoder();
    const framer = new ScanFramer();
    let idle: ReturnType<typeof setTimeout> | undefined;
    const flush = () => {
      const scan = framer.flush();
      if (scan) this.options.onScan(scan);
    };
    let errors = 0;
    try {
      // `readable` becomes null after a fatal error such as a lost link.
      while (this.port.readable && this.wanted) {
        this.reader = this.port.readable.getReader();
        try {
          for (;;) {
            const { value, done } = await this.reader.read();
            if (done) return;
            errors = 0;
            this.gotData = true;
            clearTimeout(idle);
            for (const scan of framer.push(decoder.decode(value, { stream: true }))) this.options.onScan(scan);
            if (framer.hasPending) idle = setTimeout(flush, this.options.idleFlushMs);
          }
        } catch {
          // A non-fatal error leaves a stream in place and the loop reads
          // on; a fatal one clears `readable` and ends the loop. A stream
          // that only ever fails is treated as a lost link.
          errors += 1;
          if (errors >= MAX_READ_ERRORS) return;
        } finally {
          this.reader.releaseLock();
          this.reader = null;
        }
      }
    } finally {
      clearTimeout(idle);
    }
  }

  private async closePort(): Promise<void> {
    try {
      await this.port.close();
    } catch {
      /* already closed */
    }
  }
}
