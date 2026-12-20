import { afterEach, describe, expect, it, vi } from "vitest";
import { FakePort, FakeSerial, until } from "./__fixtures__/fakeSerial";
import { ScanFramer, SerialScanner, type SerialStatus } from "./serialScanner";

const GS = "\x1d";
const RS = "\x1e";
const EOT = "\x04";

describe("ScanFramer", () => {
  it("ends a scan at a carriage return and keeps the rest for later", () => {
    const framer = new ScanFramer();
    expect(framer.push("ABC\rDE")).toEqual(["ABC"]);
    expect(framer.hasPending).toBe(true);
    expect(framer.push("F\r")).toEqual(["DEF"]);
    expect(framer.hasPending).toBe(false);
  });

  it("counts CR+LF once and skips empty lines", () => {
    expect(new ScanFramer().push("A\r\nB\n\n\r")).toEqual(["A", "B"]);
  });

  it("returns several scans that arrived in one packet, in order", () => {
    expect(new ScanFramer().push("ONE\rTWO\rTHREE\r")).toEqual(["ONE", "TWO", "THREE"]);
  });

  it("hands over text that never got a line end", () => {
    const framer = new ScanFramer();
    expect(framer.push("NO-SUFFIX")).toEqual([]);
    expect(framer.flush()).toBe("NO-SUFFIX");
    expect(framer.flush()).toBeNull();
  });

  it("drops an endless run of text instead of keeping it", () => {
    const framer = new ScanFramer();
    expect(framer.push("x".repeat(9000))).toEqual([]);
    expect(framer.hasPending).toBe(false);
  });
});

describe("SerialScanner", () => {
  let scanner: SerialScanner | null = null;
  const scans: string[] = [];
  const statuses: SerialStatus[] = [];

  function connect(port: FakePort, serial: FakeSerial | null = null) {
    scans.length = 0;
    statuses.length = 0;
    scanner = new SerialScanner(port, {
      serial,
      onScan: code => scans.push(code),
      onStatus: status => statuses.push(status),
      firstRetryMs: 5,
      retryMs: 5,
      idleFlushMs: 20,
      watchdogMs: 5,
    });
    void scanner.start();
    return scanner;
  }

  afterEach(async () => {
    await scanner?.stop();
    scanner = null;
  });

  it("opens the port and delivers each scan once, control characters intact", async () => {
    const port = new FakePort();
    connect(port);
    await until(() => statuses.includes("connected"));

    const label = `[)>${RS}06${GS}1PLM358${GS}Q100${RS}${EOT}`;
    port.send(`${label}\r`);
    port.send("SM-AB");
    port.send("CD-1234\r");
    await until(() => scans.length === 2);

    expect(scans).toEqual([label, "SM-ABCD-1234"]);
    expect(statuses).toEqual(["connecting", "connected"]);
  });

  it("delivers a scan with no line end after a short silence", async () => {
    const port = new FakePort();
    connect(port);
    await until(() => statuses.includes("connected"));

    port.send("NO-SUFFIX");
    await until(() => scans.length === 1);

    expect(scans).toEqual(["NO-SUFFIX"]);
  });

  it("closes the port after a lost link and reconnects when the scanner is back", async () => {
    const port = new FakePort();
    connect(port);
    await until(() => statuses.includes("connected"));

    port.unreachable = new Error("asleep");
    port.lose();
    await until(() => statuses.includes("waiting"));
    // Closed before every new attempt: an open port refuses `open()`.
    expect(port.closes).toBe(1);
    expect(port.open_).toBe(false);

    port.unreachable = null;
    await until(() => statuses.filter(s => s === "connected").length === 2);
    port.send("BACK\r");
    await until(() => scans.length === 1);

    expect(scans).toEqual(["BACK"]);
    expect(port.opens).toBe(2);
  });

  it("notices a link that dropped without a read error", async () => {
    const port = new FakePort();
    port.connected = true;
    connect(port);
    await until(() => statuses.includes("connected"));

    port.connected = false;
    port.unreachable = new Error("asleep");
    await until(() => statuses.includes("waiting"));

    expect(port.closes).toBeGreaterThanOrEqual(1);
  });

  it("drops the link when the browser reports this port disconnected", async () => {
    const port = new FakePort();
    const serial = new FakeSerial();
    connect(port, serial);
    await until(() => statuses.includes("connected"));

    port.unreachable = new Error("asleep");
    const event = new Event("disconnect");
    Object.defineProperty(event, "target", { value: port });
    serial.dispatchEvent(event);
    await until(() => statuses.includes("waiting"));

    expect(port.open_).toBe(false);
  });

  it("closes and reopens a port that was left open in a broken state", async () => {
    const port = new FakePort();
    port.leaveBroken();
    connect(port);
    await until(() => statuses.includes("connected"));

    port.send("OK\r");
    await until(() => scans.length === 1);

    expect(port.closes).toBe(1);
    expect(port.opens).toBe(1);
  });

  it("keeps trying while the scanner is unreachable and retries at once when asked", async () => {
    const port = new FakePort();
    port.unreachable = new Error("asleep");
    const slow = new SerialScanner(port, {
      onScan: code => scans.push(code),
      onStatus: status => statuses.push(status),
      firstRetryMs: 60_000,
    });
    scans.length = 0;
    statuses.length = 0;
    scanner = slow;
    void slow.start();
    await until(() => statuses.includes("waiting"));

    port.unreachable = null;
    slow.retryNow();
    await until(() => statuses.includes("connected"));

    expect(port.opens).toBe(1);
  });

  it("a nudge runs an overdue retry, and leaves a pause that is not over alone", async () => {
    const port = new FakePort();
    port.unreachable = new Error("asleep");
    scans.length = 0;
    statuses.length = 0;
    scanner = new SerialScanner(port, {
      onScan: code => scans.push(code),
      onStatus: status => statuses.push(status),
      firstRetryMs: 60_000,
    });
    void scanner.start();
    await until(() => statuses.includes("waiting"));
    port.unreachable = null;

    scanner.nudge();
    await new Promise(resolve => setTimeout(resolve, 30));
    expect(port.opens).toBe(0);

    // A hidden tab's timer did not fire; a minute has passed.
    const later = Date.now() + 61_000;
    const clock = vi.spyOn(Date, "now").mockReturnValue(later);
    scanner.nudge();
    clock.mockRestore();
    await until(() => statuses.includes("connected"));

    expect(port.opens).toBe(1);
  });

  it("reads on after a read error the port recovers from", async () => {
    const port = new FakePort();
    connect(port);
    await until(() => statuses.includes("connected"));

    port.glitch();
    port.send("AFTER-GLITCH\r");
    await until(() => scans.length === 1);

    expect(scans).toEqual(["AFTER-GLITCH"]);
    expect(port.closes).toBe(0);
    expect(statuses).toEqual(["connecting", "connected"]);
  });

  it("gives a stream that only fails up as a lost link instead of spinning on it", async () => {
    const port = new FakePort();
    connect(port);
    await until(() => statuses.includes("connected"));

    port.unreachable = new Error("asleep");
    port.jam();
    await until(() => statuses.includes("waiting"));

    expect(port.open_).toBe(false);
  });

  it("does not restart the retry schedule for a link that opens and drops at once", async () => {
    const port = new FakePort();
    scans.length = 0;
    statuses.length = 0;
    scanner = new SerialScanner(port, {
      onScan: code => scans.push(code),
      onStatus: status => {
        statuses.push(status);
        if (status === "connected") setTimeout(() => port.lose(), 0);
      },
      firstRetryMs: 5,
      retryMs: 60_000,
      stableMs: 60_000,
    });
    void scanner.start();
    await until(() => port.opens === 2);
    await new Promise(resolve => setTimeout(resolve, 100));

    // One quick retry, then the long pause: not an open every few ms.
    expect(port.opens).toBe(2);
  });

  it("starts the retry schedule afresh after a link that delivered a scan", async () => {
    const port = new FakePort();
    scans.length = 0;
    statuses.length = 0;
    scanner = new SerialScanner(port, {
      onScan: code => scans.push(code),
      onStatus: status => {
        statuses.push(status);
        if (status === "connected") {
          port.send("X\r");
          setTimeout(() => port.lose(), 5);
        }
      },
      firstRetryMs: 5,
      retryMs: 60_000,
      stableMs: 60_000,
    });
    void scanner.start();

    await until(() => port.opens >= 4);

    expect(scans.length).toBeGreaterThanOrEqual(3);
  });

  it("a paced retry leaves a pause that has only just begun alone", async () => {
    const port = new FakePort();
    port.unreachable = new Error("asleep");
    scans.length = 0;
    statuses.length = 0;
    scanner = new SerialScanner(port, {
      onScan: code => scans.push(code),
      onStatus: status => statuses.push(status),
      firstRetryMs: 60_000,
    });
    void scanner.start();
    await until(() => statuses.includes("waiting"));
    port.unreachable = null;

    scanner.retryNow(60_000);
    await new Promise(resolve => setTimeout(resolve, 30));
    expect(port.opens).toBe(0);

    scanner.retryNow();
    await until(() => statuses.includes("connected"));
  });

  it("stop during a slow open leaves the port closed and never reports connected", async () => {
    const port = new FakePort();
    port.openDelayMs = 40;
    connect(port);
    await new Promise(resolve => setTimeout(resolve, 10));

    await scanner?.stop();

    expect(port.open_).toBe(false);
    expect(statuses).toEqual(["connecting"]);
  });

  it("stop during the retry pause ends at once and removes its listeners", async () => {
    const port = new FakePort();
    port.unreachable = new Error("asleep");
    const serial = new FakeSerial();
    const removed = vi.spyOn(serial, "removeEventListener");
    scans.length = 0;
    statuses.length = 0;
    scanner = new SerialScanner(port, {
      serial,
      onScan: code => scans.push(code),
      onStatus: status => statuses.push(status),
      firstRetryMs: 60_000,
    });
    const running = scanner.start();
    await until(() => statuses.includes("waiting"));

    await scanner.stop();
    await running;

    expect(removed.mock.calls.map(call => call[0]).sort()).toEqual(["connect", "disconnect"]);
    // One use only: a stopped scanner does not come back.
    await scanner.start();
    expect(port.opens).toBe(0);
  });

  it("stop closes the port and ends the run", async () => {
    const port = new FakePort();
    const running = connect(port).start();
    await until(() => statuses.includes("connected"));

    await scanner?.stop();
    await running;

    expect(port.open_).toBe(false);
    port.send("LATE\r");
    expect(scans).toEqual([]);
  });
});
