import { describe, expect, it } from "vitest";
import { bagSignature } from "@/lib/bagCode";
import { decodeBurst, decodeKey, WedgeBuffer, type WedgeKey } from "./keyboardWedge";

function burst(buf: WedgeBuffer, text: string, start = 1000, step = 5): (string | null)[] {
  return [...text].map((key, i) => buf.push({ key, time: start + i * step }));
}

describe("WedgeBuffer", () => {
  it("returns a fast burst terminated by Enter", () => {
    const buf = new WedgeBuffer();
    burst(buf, "LM358DR");
    expect(buf.push({ key: "Enter", time: 1040 })).toBe("LM358DR");
  });

  it("ignores slow human typing", () => {
    const buf = new WedgeBuffer();
    burst(buf, "LM358DR", 1000, 200);
    expect(buf.push({ key: "Enter", time: 3000 })).toBeNull();
  });

  it("drops bursts shorter than the minimum length", () => {
    const buf = new WedgeBuffer();
    burst(buf, "ab");
    expect(buf.push({ key: "Enter", time: 1012 })).toBeNull();
  });

  it("maps Ctrl separators back to control characters", () => {
    const buf = new WedgeBuffer();
    buf.push({ key: "[", time: 1 });
    buf.push({ key: ")", time: 2 });
    buf.push({ key: ">", time: 3 });
    buf.push({ key: "^", ctrlKey: true, time: 4 });
    burst(buf, "06", 5, 1);
    buf.push({ key: "]", ctrlKey: true, time: 7 });
    burst(buf, "1PX1", 8, 1);
    expect(buf.push({ key: "Enter", time: 13 })).toBe("[)>\x1e06\x1d1PX1");
  });

  it("recognises separators by physical key on non-US layouts", () => {
    // Czech QWERTZ: the reader's Ctrl+] arrives as key ")" code BracketRight.
    const buf = new WedgeBuffer();
    burst(buf, "[)>", 1, 1);
    buf.push({ key: "ˇ", code: "Digit6", ctrlKey: true, time: 4 });
    burst(buf, "06", 5, 1);
    buf.push({ key: ")", code: "BracketRight", ctrlKey: true, time: 7 });
    burst(buf, "1PX1", 8, 1);
    expect(buf.push({ key: "Enter", time: 13 })).toBe("[)>\x1e06\x1d1PX1");
  });

  it("keeps AltGr characters (Ctrl+Alt) as typed", () => {
    // Czech AltGr+X = "#" — Windows reports it with ctrlKey and altKey.
    const buf = new WedgeBuffer();
    buf.push({ key: "K", time: 1 });
    buf.push({ key: "#", code: "KeyX", ctrlKey: true, altKey: true, time: 2 });
    buf.push({ key: "]", code: "KeyG", ctrlKey: true, altKey: true, time: 3 });
    burst(buf, "4486", 4, 1);
    expect(buf.push({ key: "Enter", time: 9 })).toBe("K#]4486");
  });

  it("ignores modifier keys and starts fresh after a pause", () => {
    const buf = new WedgeBuffer();
    burst(buf, "junk", 0);
    buf.push({ key: "Shift", time: 500 });
    burst(buf, "ABCD", 501);
    expect(buf.push({ key: "Enter", time: 520 })).toBe("ABCD");
  });

  it("survives the irregular spacing of a Bluetooth reader", () => {
    const buf = new WedgeBuffer();
    const times = [0, 0, 1, 76, 76, 77, 150, 151];
    [..."AB12CD34"].forEach((key, i) => buf.push({ key, time: times[i] }));
    expect(buf.push({ key: "Enter", time: 152 })).toBe("AB12CD34");
  });

  it("ends a scan on Tab as well as Enter", () => {
    const buf = new WedgeBuffer();
    burst(buf, "LM358DR");
    expect(buf.push({ key: "Tab", time: 1040 })).toBe("LM358DR");
  });

  it("reads GS sent as an Alt+numpad code", () => {
    const buf = new WedgeBuffer();
    burst(buf, "06", 1, 1);
    buf.push({ key: "Alt", code: "AltLeft", altKey: true, time: 3 });
    buf.push({ key: "0", code: "Numpad0", altKey: true, time: 4 });
    buf.push({ key: "2", code: "Numpad2", altKey: true, time: 5 });
    buf.push({ key: "9", code: "Numpad9", altKey: true, time: 6 });
    burst(buf, "1PX1", 7, 1);
    expect(buf.push({ key: "Enter", time: 12 })).toBe("06\x1d1PX1");
  });

  it("reports how fast the burst was", () => {
    const buf = new WedgeBuffer();
    burst(buf, "ABCDE", 1000, 10);
    expect(buf.meanGapMs).toBe(10);
    expect(buf.continues(1050)).toBe(true);
    expect(buf.continues(1200)).toBe(false);
  });
});

/** What a Czech QWERTZ host reports for the keys a US-layout reader sends. */
const CZECH: Record<string, Omit<WedgeKey, "time">> = {
  "1": { key: "+", code: "Digit1" },
  "2": { key: "ě", code: "Digit2" },
  "3": { key: "š", code: "Digit3" },
  "4": { key: "č", code: "Digit4" },
  "5": { key: "ř", code: "Digit5" },
  "6": { key: "ž", code: "Digit6" },
  "7": { key: "ý", code: "Digit7" },
  "8": { key: "á", code: "Digit8" },
  "9": { key: "í", code: "Digit9" },
  "0": { key: "é", code: "Digit0" },
  Y: { key: "Z", code: "KeyY", shiftKey: true },
  Z: { key: "Y", code: "KeyZ", shiftKey: true },
  "-": { key: "=", code: "Minus" },
  "=": { key: "Dead", code: "Equal" },
  "/": { key: "-", code: "Slash" },
  ":": { key: '"', code: "Semicolon", shiftKey: true },
};

describe("physical-key decoding", () => {
  it("reads a US-layout reader correctly on a Czech host", () => {
    const buf = new WedgeBuffer();
    const text = "Y2Z-90=1/:345678";
    [...text].forEach((ch, i) => buf.push({ ...CZECH[ch], time: i }));
    expect(buf.push({ key: "Enter", code: "Enter", time: text.length })).toBe(text);
  });

  it("ignores Caps Lock: only Shift decides the case", () => {
    // Caps Lock on: the host reports "a" for Shift+A and "A" for a bare A.
    expect(decodeKey({ key: "a", code: "KeyA", shiftKey: true })).toBe("A");
    expect(decodeKey({ key: "A", code: "KeyA" })).toBe("a");
  });

  it("reads the numpad and falls back to the typed key without a code", () => {
    expect(decodeKey({ key: "7", code: "Numpad7" })).toBe("7");
    expect(decodeKey({ key: "x", code: "" })).toBe("x");
    expect(decodeKey({ key: "x", code: "Unidentified" })).toBe("x");
  });

  it("reads a composing key by its physical key, and skips it as typed", () => {
    expect(decodeKey({ key: "Process", code: "KeyA" })).toBe("a");
    expect(decodeKey({ key: "Dead", code: "Equal" })).toBe("=");
    expect(decodeKey({ key: "Process", code: "KeyA" }, "typed")).toBeUndefined();
  });

  it("skips named keys", () => {
    expect(decodeKey({ key: "Shift", code: "ShiftLeft" })).toBeUndefined();
    expect(decodeKey({ key: "ArrowLeft", code: "ArrowLeft" })).toBeUndefined();
  });

  it("can read keys as the host typed them instead", () => {
    expect(decodeKey({ key: "ě", code: "Digit2" }, "typed")).toBe("ě");
    const buf = new WedgeBuffer(80, 4, "typed");
    [..."ABCD"].forEach((key, i) => buf.push({ key, code: "KeyQ", time: i }));
    expect(buf.push({ key: "Enter", time: 5 })).toBe("ABCD");
  });

  it("keeps a bag label's signature when it is typed through a Czech host", async () => {
    // The camera reads these bytes; the reader types them as US keys, the
    // host mangles `key`, and the physical decode must give the bytes back.
    const raw = "[)>\x1e06\x1d1PRC0402FR-0710KL\x1dQ100\x1d1TY2Z=9\x1e\x04";
    const US: Record<string, [string, boolean]> = {
      "[": ["BracketLeft", false], ")": ["Digit0", true], ">": ["Period", true], "-": ["Minus", false],
      "=": ["Equal", false],
    };
    const keys: WedgeKey[] = [...raw].map((ch, time) => {
      if (ch === "\x1e") return { key: "ˇ", code: "Digit6", ctrlKey: true, shiftKey: true, time };
      if (ch === "\x1d") return { key: ")", code: "BracketRight", ctrlKey: true, time };
      if (ch === "\x04") return { key: "d", code: "KeyD", ctrlKey: true, time };
      if (/[0-9]/.test(ch)) return { key: "é", code: `Digit${ch}`, time };
      if (/[A-Z]/.test(ch)) return { key: "?", code: `Key${ch}`, shiftKey: true, time };
      const [code, shiftKey] = US[ch];
      return { key: "Dead", code, shiftKey, time };
    });
    const { text, terminated } = decodeBurst(keys, "physical");
    expect(terminated).toBe(false);
    expect(text).toBe(raw);
    expect(await bagSignature(text)).toBe(await bagSignature(raw));
    expect(decodeBurst(keys, "typed").text).not.toBe(raw);
  });
});
