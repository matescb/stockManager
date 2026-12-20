import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { FakePort, FakeSerial, until } from "../__fixtures__/fakeSerial";
import type { ScanEvent } from "../hub";

type Link = typeof import("../serialLink");

const NAME = "stockmgr:serial-scanner";

/** Same-process BroadcastChannel: a message reaches every other channel. */
class FakeChannel extends EventTarget {
  static all: FakeChannel[] = [];
  sent: Array<Record<string, unknown>> = [];
  constructor(readonly name: string) {
    super();
    FakeChannel.all.push(this);
  }
  postMessage(data: Record<string, unknown>): void {
    this.sent.push(data);
    for (const other of FakeChannel.all) {
      if (other !== this && other.name === this.name) {
        other.dispatchEvent(new MessageEvent("message", { data }));
      }
    }
  }
  close(): void {
    FakeChannel.all = FakeChannel.all.filter(c => c !== this);
  }
}

function abortError(): Error {
  const error = new Error("aborted");
  error.name = "AbortError";
  return error;
}

type Waiting = { run: () => void; reject: (e: Error) => void };

/** One named lock, as the Web Locks API hands it out. */
class FakeLocks {
  private holder: { reject: (e: Error) => void } | null = null;
  private queue: Waiting[] = [];

  request(_name: string, options: { steal?: boolean; signal?: AbortSignal }, callback: () => Promise<void>) {
    return new Promise<void>((resolve, reject) => {
      const me = { reject };
      const run = () => {
        this.holder = me;
        callback().then(
          () => {
            if (this.holder === me) this.release();
            resolve();
          },
          err => reject(err as Error),
        );
      };
      if (options.steal) {
        this.takeFromHolder();
        run();
      } else if (!this.holder) {
        run();
      } else {
        const waiting: Waiting = { run, reject };
        this.queue.push(waiting);
        options.signal?.addEventListener("abort", () => {
          this.queue = this.queue.filter(w => w !== waiting);
          reject(abortError());
        });
      }
    });
  }

  private takeFromHolder(): void {
    const previous = this.holder;
    this.holder = null;
    previous?.reject(abortError());
  }

  private release(): void {
    this.holder = null;
    this.queue.shift()?.run();
  }

  /** Another tab holds the lock. Returns how that tab lets go of it. */
  heldElsewhere(): () => void {
    const other = { reject: () => undefined };
    this.holder = other;
    return () => {
      if (this.holder === other) this.release();
    };
  }

  /** Another tab takes the lock over (its user clicked Connect there).
   *  Returns how that tab lets go of it again. */
  stolenElsewhere(): () => void {
    this.takeFromHolder();
    const other = { reject: () => undefined };
    this.holder = other;
    return () => {
      if (this.holder === other) this.release();
    };
  }
}

let serial: FakeSerial;
let locks: FakeLocks;
let link: Link;
let scans: ScanEvent[];
let peer: FakeChannel;
let focused: boolean;

async function load(): Promise<void> {
  vi.resetModules();
  link = await import("../serialLink");
  const hub = await import("../hub");
  scans = [];
  hub.subscribeScans(event => scans.push(event));
}

function remember(): void {
  localStorage.setItem("scanner:serial", "on");
}

beforeEach(async () => {
  localStorage.clear();
  FakeChannel.all = [];
  serial = new FakeSerial();
  locks = new FakeLocks();
  focused = true;
  vi.stubGlobal("BroadcastChannel", FakeChannel);
  Object.defineProperty(navigator, "serial", { value: serial, configurable: true });
  Object.defineProperty(navigator, "locks", { value: locks, configurable: true });
  vi.spyOn(document, "hasFocus").mockImplementation(() => focused);
  await load();
  // The test plays the part of a second stockManager tab.
  peer = new FakeChannel(NAME);
});

afterEach(() => {
  link.stopSerialLink();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  delete (navigator as unknown as Record<string, unknown>).serial;
  delete (navigator as unknown as Record<string, unknown>).locks;
});

describe("serial scanner link", () => {
  it("stays off until the user connects a scanner", async () => {
    serial.granted = [new FakePort()];
    link.startSerialLink();
    await new Promise(resolve => setTimeout(resolve, 20));

    expect(link.serialLinkState().status).toBe("off");
    expect(serial.granted[0].opens).toBe(0);
  });

  it("connects to the port the user picks and hands its scans to the hub", async () => {
    const port = new FakePort();
    serial.chosen = port;
    link.startSerialLink();

    expect(await link.connectSerialScanner()).toBe(true);
    await until(() => link.serialLinkState().status === "connected");
    port.send("SM-ABCD-1234\r");
    await until(() => scans.length === 1);

    expect(link.serialLinkState()).toMatchObject({ status: "connected", here: true });
    expect(scans[0]).toMatchObject({ code: "SM-ABCD-1234", source: "serial" });
    expect(localStorage.getItem("scanner:serial")).toBe("on");
  });

  it("changes nothing when the user closes the chooser", async () => {
    link.startSerialLink();

    expect(await link.connectSerialScanner()).toBe(false);

    expect(link.serialLinkState().status).toBe("off");
    expect(localStorage.getItem("scanner:serial")).toBeNull();
  });

  it("reopens the granted port on the next visit without asking", async () => {
    const usb = new FakePort(false);
    const bluetooth = new FakePort();
    serial.granted = [usb, bluetooth];
    remember();

    link.startSerialLink();
    await until(() => link.serialLinkState().status === "connected");

    expect(serial.requests).toBe(0);
    expect(bluetooth.opens).toBe(1);
    expect(usb.opens).toBe(0);
  });

  it("keeps waiting when the browser offers no port, and connects when one shows up", async () => {
    remember();

    link.startSerialLink();
    await until(() => link.serialLinkState().status === "waiting");
    // A USB scanner that is unplugged is not listed; that is not "forget it".
    expect(link.serialLinkState().problem).toMatch(/no scanner for this site/);
    expect(localStorage.getItem("scanner:serial")).toBe("on");

    const port = new FakePort(false);
    serial.granted = [port];
    serial.dispatchEvent(new Event("connect"));
    await until(() => link.serialLinkState().status === "connected");

    expect(port.opens).toBe(1);
  });

  it("Disconnect ends the wait for a port", async () => {
    remember();
    link.startSerialLink();
    await until(() => link.serialLinkState().status === "waiting");

    link.disconnectSerialScanner();
    serial.granted = [new FakePort()];
    serial.dispatchEvent(new Event("connect"));
    await new Promise(resolve => setTimeout(resolve, 30));

    expect(link.serialLinkState().status).toBe("off");
    expect(serial.granted[0].opens).toBe(0);
  });

  it("keeps only the port the user just picked", async () => {
    const old = new FakePort();
    const picked = new FakePort();
    serial.granted = [old];
    serial.chosen = picked;
    link.startSerialLink();

    await link.connectSerialScanner();
    await until(() => link.serialLinkState().status === "connected");

    expect(old.forgotten).toBe(true);
    expect(picked.forgotten).toBe(false);
    expect(picked.opens).toBe(1);
  });

  it("comes back after the shell was taken down and put up again", async () => {
    const port = new FakePort();
    serial.granted = [port];
    remember();
    link.startSerialLink();
    await until(() => link.serialLinkState().status === "connected");

    link.stopSerialLink();
    await until(() => !port.open_);
    expect(link.serialLinkState().status).toBe("off");

    link.startSerialLink();
    await until(() => link.serialLinkState().status === "connected");
    port.send("AGAIN\r");
    await until(() => scans.length === 1);

    expect(port.opens).toBe(2);
  });

  it("says the scanner is not reachable and keeps the browser's reason", async () => {
    const port = new FakePort();
    port.unreachable = new Error("Failed to open serial port.");
    serial.granted = [port];
    remember();

    link.startSerialLink();
    await until(() => link.serialLinkState().status === "waiting");

    expect(link.serialLinkState().problem).toBe("Failed to open serial port.");
  });

  it("disconnect closes the port, forgets the connection and tells the other tabs", async () => {
    const port = new FakePort();
    serial.chosen = port;
    link.startSerialLink();
    await link.connectSerialScanner();
    await until(() => link.serialLinkState().status === "connected");

    link.disconnectSerialScanner();
    await until(() => !port.open_);

    expect(link.serialLinkState().status).toBe("off");
    expect(localStorage.getItem("scanner:serial")).toBeNull();
    expect(peer.sent).toEqual([]);
    const own = FakeChannel.all.find(c => c !== peer);
    expect(own?.sent).toContainEqual({ t: "enabled", on: false });
  });

  it("closes the port when another tab disconnects the scanner", async () => {
    const port = new FakePort();
    serial.granted = [port];
    remember();
    link.startSerialLink();
    await until(() => link.serialLinkState().status === "connected");

    peer.postMessage({ t: "enabled", on: false });
    await until(() => !port.open_);

    expect(link.serialLinkState().status).toBe("off");
  });
});

describe("serial scanner link across tabs", () => {
  it("waits while another tab holds the port, shows that tab's status, then takes over", async () => {
    const port = new FakePort();
    serial.granted = [port];
    remember();
    const release = locks.heldElsewhere();

    link.startSerialLink();
    peer.postMessage({ t: "status", term: 1000, status: "connected", problem: null });
    await new Promise(resolve => setTimeout(resolve, 20));
    expect(link.serialLinkState()).toMatchObject({ status: "connected", here: false });
    expect(port.opens).toBe(0);

    release();
    await until(() => link.serialLinkState().here);
    await until(() => link.serialLinkState().status === "connected");

    expect(port.opens).toBe(1);
  });

  it("lets go of the port when the user connects in another tab, and waits its turn again", async () => {
    const port = new FakePort();
    serial.granted = [port];
    remember();
    link.startSerialLink();
    await until(() => link.serialLinkState().status === "connected");

    const release = locks.stolenElsewhere();
    await until(() => !port.open_);
    expect(link.serialLinkState().here).toBe(false);
    expect(port.opens).toBe(1);

    // It is in line again: when that tab closes, the port comes back here.
    release();
    await until(() => link.serialLinkState().here && link.serialLinkState().status === "connected");

    expect(port.opens).toBe(2);
  });

  it("a tab that is not in line for the port does not show another tab's status", async () => {
    link.startSerialLink();

    peer.postMessage({ t: "status", term: 1000, status: "connected", problem: null });

    expect(link.serialLinkState().status).toBe("off");
  });

  it("gets in line when another tab connects, and takes the port when that tab closes", async () => {
    const port = new FakePort();
    serial.granted = [port];
    link.startSerialLink();
    const release = locks.heldElsewhere();

    localStorage.setItem("scanner:serial", "on");
    peer.postMessage({ t: "enabled", on: true });
    peer.postMessage({ t: "status", term: 1000, status: "connected", problem: null });
    expect(link.serialLinkState()).toMatchObject({ status: "connected", here: false });

    release();
    await until(() => link.serialLinkState().here && link.serialLinkState().status === "connected");

    expect(port.opens).toBe(1);
  });

  it("ignores an earlier holder's status once a later holder has spoken", async () => {
    locks.heldElsewhere();
    remember();
    link.startSerialLink();

    peer.postMessage({ t: "status", term: 2000, status: "waiting", problem: null });
    peer.postMessage({ t: "status", term: 1000, status: "connected", problem: null });

    expect(link.serialLinkState().status).toBe("waiting");
  });

  it("offers a scan to the tab the user used last and lets it have it", async () => {
    const port = new FakePort();
    serial.granted = [port];
    remember();
    link.startSerialLink();
    await until(() => link.serialLinkState().status === "connected");
    const own = FakeChannel.all.find(c => c !== peer) as FakeChannel;

    peer.postMessage({ t: "focus", tab: "other-tab" });
    peer.addEventListener("message", event => {
      const data = (event as MessageEvent).data as { t: string; id?: string };
      if (data.t === "scan") peer.postMessage({ t: "claim", id: data.id });
    });
    port.send("FOR-THE-OTHER-TAB\r");
    await until(() => own.sent.some(m => m.t === "go"));
    await new Promise(resolve => setTimeout(resolve, 450));

    const offer = own.sent.find(m => m.t === "scan");
    expect(offer).toMatchObject({ to: "other-tab", code: "FOR-THE-OTHER-TAB" });
    expect(own.sent).toContainEqual({ t: "go", id: offer?.id });
    expect(scans).toEqual([]);
  });

  it("handles the scan itself when the other tab does not claim it", async () => {
    const port = new FakePort();
    serial.granted = [port];
    remember();
    link.startSerialLink();
    await until(() => link.serialLinkState().status === "connected");

    peer.postMessage({ t: "focus", tab: "closed-tab" });
    port.send("NOBODY-HOME\r");
    await until(() => scans.length === 1, 1500);
    port.send("NEXT\r");
    await until(() => scans.length === 2);

    expect(scans.map(s => s.code)).toEqual(["NOBODY-HOME", "NEXT"]);
  });

  it("a claim that comes too late gets no go: the scan is handled once", async () => {
    const port = new FakePort();
    serial.granted = [port];
    remember();
    link.startSerialLink();
    await until(() => link.serialLinkState().status === "connected");
    const own = FakeChannel.all.find(c => c !== peer) as FakeChannel;

    peer.postMessage({ t: "focus", tab: "busy-tab" });
    port.send("ONCE\r");
    await until(() => scans.length === 1, 1500);
    // The busy tab wakes up and claims the scan after the holder gave up.
    const offer = own.sent.find(m => m.t === "scan");
    peer.postMessage({ t: "claim", id: offer?.id });
    await new Promise(resolve => setTimeout(resolve, 30));

    expect(scans.map(s => s.code)).toEqual(["ONCE"]);
    expect(own.sent.some(m => m.t === "go")).toBe(false);
  });

  it("takes scans back when this tab gets the focus again", async () => {
    const port = new FakePort();
    serial.granted = [port];
    remember();
    link.startSerialLink();
    await until(() => link.serialLinkState().status === "connected");

    peer.postMessage({ t: "focus", tab: "other-tab" });
    window.dispatchEvent(new Event("focus"));
    port.send("MINE\r");
    await until(() => scans.length === 1);

    expect(scans[0].code).toBe("MINE");
  });

  it("claims a scan another tab offers it, and acts only on that tab's go", async () => {
    const release = locks.heldElsewhere();
    remember();
    link.startSerialLink();
    const own = FakeChannel.all.find(c => c !== peer) as FakeChannel;
    const me = own.sent.find(m => m.t === "focus")?.tab as string;

    peer.postMessage({ t: "scan", to: me, id: "peer:1", code: "OFFERED" });
    peer.postMessage({ t: "scan", to: me, id: "peer:2", code: "WITHDRAWN" });
    peer.postMessage({ t: "scan", to: "someone-else", id: "peer:3", code: "NOT-MINE" });
    await new Promise(resolve => setTimeout(resolve, 30));
    expect(own.sent).toContainEqual({ t: "claim", id: "peer:1" });
    expect(own.sent).not.toContainEqual({ t: "claim", id: "peer:3" });
    expect(scans).toEqual([]);

    peer.postMessage({ t: "go", id: "peer:1" });
    peer.postMessage({ t: "go", id: "peer:1" });
    await until(() => scans.length === 1);
    await new Promise(resolve => setTimeout(resolve, 30));

    expect(scans.map(s => s.code)).toEqual(["OFFERED"]);
    expect(scans[0].source).toBe("serial");
    release();
  });

  it("while visible and not holding the port, keeps the holding tab on time", async () => {
    vi.useFakeTimers({ toFake: ["setInterval", "clearInterval"] });
    try {
      locks.heldElsewhere();
      remember();
      link.startSerialLink();
      const own = FakeChannel.all.find(c => c !== peer) as FakeChannel;

      vi.advanceTimersByTime(3000);
      expect(own.sent.some(m => m.t === "tick")).toBe(false);

      peer.postMessage({ t: "status", term: 1000, status: "waiting", problem: null });
      vi.advanceTimersByTime(3000);
      expect(own.sent.filter(m => m.t === "tick")).toHaveLength(1);
    } finally {
      vi.useRealTimers();
    }
  });

  it("does its overdue work when a visible tab ticks", async () => {
    const port = new FakePort();
    port.connected = true;
    serial.granted = [port];
    remember();
    link.startSerialLink();
    await until(() => link.serialLinkState().status === "connected");

    // The link dropped silently; this tab's own timers are not relied on.
    port.unreachable = new Error("asleep");
    port.connected = false;
    peer.postMessage({ t: "tick" });
    // Well inside the scanner's own one-second check.
    await until(() => link.serialLinkState().status === "waiting", 300);

    expect(port.open_).toBe(false);
  });

  it("tells a tab that just opened its status and whether it has the focus", async () => {
    const port = new FakePort();
    serial.granted = [port];
    remember();
    link.startSerialLink();
    await until(() => link.serialLinkState().status === "connected");
    const own = FakeChannel.all.find(c => c !== peer) as FakeChannel;
    own.sent.length = 0;

    peer.postMessage({ t: "hello" });

    expect(own.sent).toContainEqual(expect.objectContaining({ t: "status", status: "connected", problem: null }));
    expect(own.sent.some(m => m.t === "focus")).toBe(true);
  });
});

describe("a browser without Web Serial", () => {
  it("reports that and does nothing", async () => {
    delete (navigator as unknown as Record<string, unknown>).serial;
    await load();

    link.startSerialLink();

    expect(link.serialLinkState().status).toBe("unsupported");
    expect(await link.connectSerialScanner()).toBe(false);
  });
});
