import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, render } from "@testing-library/react";
import { useState } from "react";
import { Modal } from "@/components/Modal";
import {
  raiseScanBarrier,
  registerScanHandler,
  reserveScanScope,
  resetScanHub,
  subscribeScans,
  type ScanEvent,
  type ScanHandler,
} from "../hub";
import { useScanHandler } from "../useScanHandler";

let clock = 1000;

/** Fire one real keydown with a controlled timestamp; returns the event. */
function press(target: EventTarget, init: KeyboardEventInit, gap = 5): KeyboardEvent {
  clock += gap;
  const event = new KeyboardEvent("keydown", { bubbles: true, cancelable: true, ...init });
  Object.defineProperty(event, "timeStamp", { value: clock });
  target.dispatchEvent(event);
  return event;
}

const CODE_OF: Record<string, string> = { " ": "Space", "-": "Minus" };

function keyInit(ch: string): KeyboardEventInit {
  if (/[0-9]/.test(ch)) return { key: ch, code: `Digit${ch}` };
  if (/[a-z]/i.test(ch)) return { key: ch, code: `Key${ch.toUpperCase()}`, shiftKey: ch !== ch.toLowerCase() };
  return { key: ch, code: CODE_OF[ch] ?? "" };
}

/** Type `text` as a reader would, then the terminator. In a field the
 *  characters are also inserted, as the browser would have done. */
function scan(target: EventTarget, text: string, { gap = 5, end = "Enter" } = {}): KeyboardEvent {
  clock += 1000;
  for (const ch of text) {
    press(target, keyInit(ch), gap);
    if (target instanceof HTMLInputElement) target.value += ch;
  }
  return press(target, { key: end, code: end }, gap);
}

const settle = () => new Promise(resolve => setTimeout(resolve, 5));

function handler(result?: unknown): ScanHandler & ReturnType<typeof vi.fn> {
  return vi.fn(() => result) as ScanHandler & ReturnType<typeof vi.fn>;
}

beforeEach(() => {
  localStorage.clear();
  resetScanHub();
});
afterEach(() => {
  cleanup();
  document.body.innerHTML = "";
});

describe("scan hub: who gets the scan", () => {
  it("delivers a burst typed with nothing focused and swallows the terminator", () => {
    const h = handler();
    registerScanHandler(() => h, "global");
    const enter = scan(document.body, "AB12CD34");
    expect(h).toHaveBeenCalledOnce();
    expect(h).toHaveBeenCalledWith("AB12CD34");
    expect(enter.defaultPrevented).toBe(true);
  });

  it("ignores slow typing", () => {
    const h = handler();
    registerScanHandler(() => h, "global");
    scan(document.body, "AB12CD34", { gap: 200 });
    expect(h).not.toHaveBeenCalled();
  });

  it("prefers the higher layer whatever the mount order", () => {
    const panel = handler();
    const page = handler();
    registerScanHandler(() => panel, "panel");
    registerScanHandler(() => page, "page");
    scan(document.body, "AB12CD34");
    expect(panel).toHaveBeenCalledOnce();
    expect(page).not.toHaveBeenCalled();
  });

  it("prefers the handler enabled last inside a layer", () => {
    const first = handler();
    const second = handler();
    registerScanHandler(() => first, "panel");
    registerScanHandler(() => second, "panel");
    scan(document.body, "AB12CD34");
    expect(second).toHaveBeenCalledOnce();
    expect(first).not.toHaveBeenCalled();
  });

  it('hands a scan on when a handler returns "pass"', () => {
    const page = handler("pass");
    const global = handler();
    registerScanHandler(() => global, "global");
    registerScanHandler(() => page, "page");
    scan(document.body, "AB12CD34");
    expect(page).toHaveBeenCalledOnce();
    expect(global).toHaveBeenCalledOnce();
    expect(global).toHaveBeenCalledWith("AB12CD34");
  });

  it("delivers scans one at a time, waiting for an async handler", async () => {
    const order: string[] = [];
    let release: () => void = () => {};
    const slow: ScanHandler = code => {
      order.push(`start ${code}`);
      if (code !== "FIRST001") return undefined;
      return new Promise<void>(resolve => {
        release = () => {
          order.push("first done");
          resolve();
        };
      });
    };
    registerScanHandler(() => slow, "global");
    scan(document.body, "FIRST001");
    scan(document.body, "SECOND02");
    await settle();
    expect(order).toEqual(["start FIRST001"]);
    release();
    await settle();
    expect(order).toEqual(["start FIRST001", "first done", "start SECOND02"]);
  });

  it("keeps going after a handler throws", async () => {
    const errors = vi.spyOn(console, "error").mockImplementation(() => {});
    const seen: string[] = [];
    registerScanHandler(
      () => code => {
        seen.push(code);
        if (code === "BROKEN01") throw new Error("boom");
      },
      "global",
    );
    scan(document.body, "BROKEN01");
    scan(document.body, "AB12CD34");
    await settle();
    expect(seen).toEqual(["BROKEN01", "AB12CD34"]);
    errors.mockRestore();
  });
});

describe("scan hub: barriers", () => {
  it("keeps scans from handlers behind an open dialog", async () => {
    const page = handler();
    const events: ScanEvent[] = [];
    registerScanHandler(() => page, "page");
    subscribeScans(e => events.push(e));
    const release = raiseScanBarrier(reserveScanScope());
    scan(document.body, "AB12CD34");
    await settle();
    expect(page).not.toHaveBeenCalled();
    expect(events.map(e => e.takenBy)).toEqual(["blocked"]);
    release();
    scan(document.body, "AB12CD34");
    expect(page).toHaveBeenCalledOnce();
  });

  it("lets a dialog-layer handler enabled after the barrier through", () => {
    const early = handler();
    const late = handler();
    registerScanHandler(() => early, "dialog");
    raiseScanBarrier(reserveScanScope());
    registerScanHandler(() => late, "dialog");
    scan(document.body, "AB12CD34");
    expect(late).toHaveBeenCalledOnce();
    expect(early).not.toHaveBeenCalled();
  });

  it("delivers to a handler rendered inside the open Modal, not the page", () => {
    const inside = handler();
    const page = handler();
    function Inner() {
      useScanHandler(inside);
      return <button type="button">ok</button>;
    }
    function Page() {
      useScanHandler(page, { layer: "panel" });
      const [open] = useState(true);
      return (
        <Modal open={open} onClose={() => {}} title="Dialog">
          <Inner />
        </Modal>
      );
    }
    render(<Page />);
    scan(document.body, "AB12CD34");
    expect(inside).toHaveBeenCalledOnce();
    expect(inside).toHaveBeenCalledWith("AB12CD34");
    expect(page).not.toHaveBeenCalled();
  });

  it("blocks the page while a Modal without a scan handler is open", () => {
    const page = handler();
    function Page() {
      useScanHandler(page);
      return (
        <Modal open onClose={() => {}} title="Confirm">
          <button type="button">Delete</button>
        </Modal>
      );
    }
    render(<Page />);
    scan(document.body, "AB12CD34");
    expect(page).not.toHaveBeenCalled();
  });
});

describe("scan hub: keys that would act on the page", () => {
  it("swallows Space and its keyup inside a burst, so a focused button is not clicked", () => {
    registerScanHandler(() => handler(), "global");
    const button = document.createElement("button");
    document.body.append(button);
    clock += 1000;
    press(button, keyInit("A"));
    press(button, keyInit("B"));
    const space = press(button, keyInit(" "));
    expect(space.defaultPrevented).toBe(true);
    const up = new KeyboardEvent("keyup", { key: " ", code: "Space", bubbles: true, cancelable: true });
    button.dispatchEvent(up);
    expect(up.defaultPrevented).toBe(true);
  });

  it("stops a row's own Enter handler from seeing the end of a scan", () => {
    registerScanHandler(() => handler(), "global");
    const row = document.createElement("div");
    row.tabIndex = 0;
    const onRowKey = vi.fn();
    row.addEventListener("keydown", onRowKey);
    document.body.append(row);
    scan(row, "AB12CD34");
    expect(onRowKey.mock.calls.map(c => (c[0] as KeyboardEvent).key)).not.toContain("Enter");
  });

  it("leaves a lone Space and held keys alone", () => {
    registerScanHandler(() => handler(), "global");
    clock += 1000;
    expect(press(document.body, keyInit(" ")).defaultPrevented).toBe(false);
    expect(press(document.body, { ...keyInit(" "), repeat: true }).defaultPrevented).toBe(false);
  });
});

describe("scan hub: what a person presses is left alone", () => {
  it("swallows the second terminator of a CR+LF suffix, and nothing after that", () => {
    const h = handler();
    registerScanHandler(() => h, "page", null);
    const clicked = vi.fn();
    const button = document.createElement("button");
    button.addEventListener("keydown", e => e.key === "Enter" && clicked());
    document.body.append(button);
    button.focus();

    scan(button, "AB12CD34");
    const second = press(button, { key: "Enter", code: "Enter" }, 4);
    expect(second.defaultPrevented).toBe(true);
    expect(clicked).not.toHaveBeenCalled();
    expect(h).toHaveBeenCalledOnce();

    // A person pressing Enter a moment later is a person.
    const later = press(button, { key: "Enter", code: "Enter" }, 400);
    expect(later.defaultPrevented).toBe(false);
    expect(clicked).toHaveBeenCalledOnce();
    button.remove();
  });

  it("takes a line feed sent as Ctrl+J for the second terminator", () => {
    const h = handler();
    registerScanHandler(() => h, "page", null);
    scan(document.body, "AB12CD34");
    press(document.body, { key: "Control", code: "ControlLeft", ctrlKey: true }, 2);
    expect(press(document.body, { key: "j", code: "KeyJ", ctrlKey: true }, 2).defaultPrevented).toBe(true);
    expect(h).toHaveBeenCalledOnce();
  });

  it("delivers a second scan that follows the first at once", async () => {
    const h = handler();
    registerScanHandler(() => h, "page", null);
    scan(document.body, "AB12CD34");
    // Straight on, well inside the gap limit: continuous mode on a stand.
    for (const ch of "EF56GH78") press(document.body, keyInit(ch), 3);
    press(document.body, { key: "Enter", code: "Enter" }, 3);
    await settle();
    expect(h.mock.calls.map(c => c[0])).toEqual(["AB12CD34", "EF56GH78"]);
  });

  it("does not swallow Enter or Tab one key after a letter or a Space", () => {
    registerScanHandler(() => handler(), "page", null);
    const seen = vi.fn();
    const item = document.createElement("div");
    item.tabIndex = 0;
    item.addEventListener("keydown", e => seen(e.key));
    document.body.append(item);
    item.focus();

    clock += 1000;
    press(item, keyInit("n"), 5);
    expect(press(item, { key: "Enter", code: "Enter" }, 30).defaultPrevented).toBe(false);
    clock += 1000;
    press(item, { key: " ", code: "Space" }, 5);
    expect(press(item, { key: "Tab", code: "Tab" }, 30).defaultPrevented).toBe(false);
    expect(seen.mock.calls.map(c => c[0])).toEqual(["n", "Enter", " ", "Tab"]);
    item.remove();
  });

  it("forgets a swallowed Space when the window loses focus before its keyup", () => {
    registerScanHandler(() => handler(), "page", null);
    const button = document.createElement("button");
    document.body.append(button);
    button.focus();

    clock += 1000;
    press(button, keyInit("A"));
    press(button, keyInit("B"));
    expect(press(button, { key: " ", code: "Space" }).defaultPrevented).toBe(true);
    window.dispatchEvent(new Event("blur"));

    const keyup = new KeyboardEvent("keyup", { key: " ", code: "Space", bubbles: true, cancelable: true });
    button.dispatchEvent(keyup);
    expect(keyup.defaultPrevented).toBe(false);
    button.remove();
  });

  it("keeps a dead key's character in a scan field while the layout is composing", async () => {
    const h = handler();
    registerScanHandler(() => h, "page", null);
    const field = document.createElement("input");
    field.setAttribute("data-scan-field", "");
    document.body.append(field);
    field.focus();

    clock += 1000;
    press(field, keyInit("A"));
    // On a Czech layout the reader's "=" is a dead key; the next key composes.
    press(field, { key: "Dead", code: "Equal" });
    press(field, { key: "Process", code: "KeyB", shiftKey: true, isComposing: true });
    press(field, keyInit("7"));
    press(field, { key: "Enter", code: "Enter" });
    await settle();
    expect(h).toHaveBeenCalledWith("A=B7");
    field.remove();
  });
});

describe("scan hub: text fields", () => {
  function field(mode?: string): HTMLInputElement {
    const input = document.createElement("input");
    if (mode !== undefined) input.setAttribute("data-scan-field", mode);
    document.body.append(input);
    return input;
  }

  it("leaves a plain field alone", () => {
    const h = handler();
    registerScanHandler(() => h, "global");
    const input = field();
    const enter = scan(input, "AB12CD34");
    expect(h).not.toHaveBeenCalled();
    expect(input.value).toBe("AB12CD34");
    expect(enter.defaultPrevented).toBe(false);
  });

  it("takes a scan back out of a scan field and delivers it", () => {
    const h = handler();
    registerScanHandler(() => h, "global");
    const input = field("");
    input.value = "kept";
    const onInput = vi.fn();
    input.addEventListener("input", onInput);
    const enter = scan(input, "AB12CD34");
    expect(h).toHaveBeenCalledOnce();
    expect(h).toHaveBeenCalledWith("AB12CD34");
    expect(input.value).toBe("kept");
    expect(onInput).toHaveBeenCalledOnce();
    expect(enter.defaultPrevented).toBe(true);
  });

  it("does not treat quick typing in a scan field as a scan", () => {
    const h = handler();
    registerScanHandler(() => h, "global");
    const input = field("");
    const enter = scan(input, "resistor", { gap: 70 });
    expect(h).not.toHaveBeenCalled();
    expect(input.value).toBe("resistor");
    expect(enter.defaultPrevented).toBe(false);
  });

  it('corrects a "text" scan field to what the reader sent', () => {
    const h = handler();
    registerScanHandler(() => h, "global");
    const input = field("text");
    input.value = "MPN ";
    clock += 1000;
    // Czech host: the reader's "2" and "Y" arrive as "ě" and "z".
    const typed: Array<[KeyboardEventInit, string]> = [
      [{ key: "ě", code: "Digit2" }, "ě"],
      [{ key: "N", code: "KeyN", shiftKey: true }, "N"],
      [{ key: "é", code: "Digit0" }, "é"],
      [{ key: "é", code: "Digit0" }, "é"],
      [{ key: "é", code: "Digit0" }, "é"],
      [{ key: "ě", code: "Digit2" }, "ě"],
      [{ key: "Z", code: "KeyY", shiftKey: true }, "Z"],
    ];
    for (const [init, inserted] of typed) {
      press(input, init);
      input.value += inserted;
    }
    const enter = press(input, { key: "Enter", code: "Enter" });
    expect(input.value).toBe("MPN 2N0002Y");
    expect(enter.defaultPrevented).toBe(false);
    expect(h).not.toHaveBeenCalled();
  });
});
