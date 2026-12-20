/**
 * Stand-ins for the Web Serial API, for tests. `FakePort` behaves like a
 * Bluetooth serial port in the ways `serialScanner.ts` depends on: after
 * a lost link `readable` is null but the port still counts as open, and
 * opening it again fails until it has been closed.
 */
import type { SerialLike, SerialPortLike } from "../serialScanner";

function named(name: string, message = name): Error {
  const error = new Error(message);
  error.name = name;
  return error;
}

export class FakePort implements SerialPortLike {
  connected: boolean | undefined = undefined;
  opens = 0;
  closes = 0;
  /** Thrown by `open()` while set: the scanner is asleep. */
  unreachable: Error | null = null;
  private isOpen = false;
  private stream: ReadableStream<Uint8Array> | null = null;
  private controller: ReadableStreamDefaultController<Uint8Array> | null = null;

  constructor(private readonly bluetooth = true) {}

  get readable(): ReadableStream<Uint8Array> | null {
    return this.stream;
  }

  async open(): Promise<void> {
    if (this.isOpen) throw named("InvalidStateError", "The port is already open.");
    if (this.unreachable) throw this.unreachable;
    this.isOpen = true;
    this.opens += 1;
    this.stream = new ReadableStream<Uint8Array>({
      start: controller => {
        this.controller = controller;
      },
    });
  }

  async close(): Promise<void> {
    if (!this.isOpen) throw named("InvalidStateError", "The port is already closed.");
    this.isOpen = false;
    this.closes += 1;
    this.stream = null;
    this.controller = null;
  }

  getInfo(): { bluetoothServiceClassId?: string } {
    return this.bluetooth ? { bluetoothServiceClassId: "00001101-0000-1000-8000-00805f9b34fb" } : {};
  }

  /** The scanner sends bytes. */
  send(text: string): void {
    this.controller?.enqueue(new TextEncoder().encode(text));
  }

  /** The link drops with a read error: the port stays "open", unusable. */
  lose(): void {
    const controller = this.controller;
    this.controller = null;
    this.stream = null;
    controller?.error(named("NetworkError", "The device has been lost."));
  }

  /** A port that an earlier session left open in a broken state. */
  leaveBroken(): void {
    this.isOpen = true;
    this.stream = null;
  }

  get open_(): boolean {
    return this.isOpen;
  }
}

export class FakeSerial extends EventTarget implements SerialLike {
  granted: FakePort[] = [];
  /** What the browser's chooser returns; null = the user closed it. */
  chosen: FakePort | null = null;
  requests = 0;

  async requestPort(): Promise<SerialPortLike> {
    this.requests += 1;
    if (!this.chosen) throw named("NotFoundError", "No port selected by the user.");
    if (!this.granted.includes(this.chosen)) this.granted.push(this.chosen);
    return this.chosen;
  }

  async getPorts(): Promise<SerialPortLike[]> {
    return [...this.granted];
  }
}

/** Wait until `check` holds (polling), or fail after `timeoutMs`. */
export async function until(check: () => boolean, timeoutMs = 1000): Promise<void> {
  const deadline = Date.now() + timeoutMs;
  while (!check()) {
    if (Date.now() > deadline) throw new Error("condition not reached in time");
    await new Promise(resolve => setTimeout(resolve, 2));
  }
}
