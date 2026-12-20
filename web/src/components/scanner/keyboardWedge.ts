/**
 * USB / Bluetooth "keyboard wedge" barcode readers type the decoded code
 * as keystrokes followed by Enter. `WedgeBuffer` tells such a burst apart
 * from a human typing: every key of a scan arrives within a few ms of the
 * previous one, so a gap longer than `maxGapMs` starts a new buffer.
 *
 * A reader sends physical keys (HID usages), not characters, and it sends
 * the ones a US keyboard would need. The operating system then turns each
 * key into whatever the ACTIVE layout types there: on Czech QWERTZ the
 * digit row gives "+ěščřžýáíé", Y and Z swap, and "=" is a dead key that
 * types nothing at all. Characters are therefore decoded from the
 * physical key (`code`) and Shift through a US table, which makes the
 * host layout, Caps Lock and dead keys irrelevant. `key` is the fallback
 * for events with no usable `code` (virtual keyboards, some remote
 * desktops), and it is used as typed when AltGr is held: a reader set to
 * a US layout never presses AltGr, so that is either a person or a reader
 * configured for the host's own layout.
 *
 * DataMatrix bag codes carry ASCII control separators (RS 0x1e, GS 0x1d,
 * EOT 0x04). Readers in "function key" mode send them as Ctrl+^, Ctrl+]
 * and Ctrl+D; some send them as an Alt+numpad code (Alt+029) instead.
 * Both are mapped back here so `bagSignature()` sees the same raw bytes
 * the camera decoder would have produced.
 */

const CTRL_KEYS: Record<string, string> = {
  "]": "\x1d", // GS
  "^": "\x1e", // RS
  "6": "\x1e", // Ctrl+Shift+6 on US layouts
  d: "\x04", // EOT
  D: "\x04",
};

// Same separators by physical key, for layouts where `key` differs.
const CTRL_CODES: Record<string, string> = {
  BracketRight: "\x1d", // GS
  Digit6: "\x1e", // RS (Ctrl+Shift+6 = Ctrl+^)
  KeyD: "\x04", // EOT
};

/** Physical key -> [unshifted, shifted] on a US ANSI keyboard. */
const US_KEYS: Record<string, readonly [string, string]> = {
  Backquote: ["`", "~"],
  Digit1: ["1", "!"],
  Digit2: ["2", "@"],
  Digit3: ["3", "#"],
  Digit4: ["4", "$"],
  Digit5: ["5", "%"],
  Digit6: ["6", "^"],
  Digit7: ["7", "&"],
  Digit8: ["8", "*"],
  Digit9: ["9", "("],
  Digit0: ["0", ")"],
  Minus: ["-", "_"],
  Equal: ["=", "+"],
  BracketLeft: ["[", "{"],
  BracketRight: ["]", "}"],
  Backslash: ["\\", "|"],
  Semicolon: [";", ":"],
  Quote: ["'", '"'],
  Comma: [",", "<"],
  Period: [".", ">"],
  Slash: ["/", "?"],
  Space: [" ", " "],
  NumpadDivide: ["/", "/"],
  NumpadMultiply: ["*", "*"],
  NumpadSubtract: ["-", "-"],
  NumpadAdd: ["+", "+"],
  NumpadDecimal: [".", "."],
};

const LETTER_CODE = /^Key([A-Z])$/;
const NUMPAD_DIGIT = /^Numpad([0-9])$/;

/** How printable characters are read: by physical key (a reader left on
 *  its US default — works on any host layout) or as the host typed them
 *  (a reader configured for the host's own layout). */
export type DecodeMode = "physical" | "typed";

export type WedgeKey = {
  key: string;
  code?: string;
  shiftKey?: boolean;
  ctrlKey?: boolean;
  altKey?: boolean;
  time: number;
};

/** The control character a Ctrl chord stands for, or undefined. */
export function ctrlSeparator(k: Pick<WedgeKey, "key" | "code" | "ctrlKey" | "altKey">): string | undefined {
  if (!k.ctrlKey || k.altKey) return undefined;
  return CTRL_KEYS[k.key] ?? (k.code ? CTRL_CODES[k.code] : undefined);
}

/** The character a US keyboard types for this physical key, or undefined
 *  when the key is not in the table. */
export function usCharacter(code: string | undefined, shift: boolean): string | undefined {
  if (!code) return undefined;
  const letter = LETTER_CODE.exec(code);
  if (letter) return shift ? letter[1] : letter[1].toLowerCase();
  const digit = NUMPAD_DIGIT.exec(code);
  if (digit) return digit[1];
  const pair = US_KEYS[code];
  return pair ? pair[shift ? 1 : 0] : undefined;
}

/** The printable character one keydown contributes to a scan, or
 *  undefined (modifier, navigation key). */
export function decodeKey(k: Omit<WedgeKey, "time">, mode: DecodeMode = "physical"): string | undefined {
  // "Process" / "Dead" / "Unidentified" and named keys are longer than one
  // character. In physical mode a dead key, and the key composed with it
  // (reported as "Process" by some browsers), still decode through `code`:
  // the reader pressed that key whatever the layout is doing with it.
  const typed = k.key.length === 1 ? k.key : undefined;
  // AltGr (reported as Ctrl+Alt on Windows) is never pressed by a reader
  // on a US layout: keep what the host typed.
  if (mode === "typed" || k.altKey) return typed;
  return usCharacter(k.code, Boolean(k.shiftKey)) ?? typed;
}

export const DEFAULT_MAX_GAP_MS = 80;
export const DEFAULT_MIN_LENGTH = 4;

export class WedgeBuffer {
  private buf = "";
  private first = -Infinity;
  private last = -Infinity;
  private keys = 0;
  private altDigits = "";

  constructor(
    private readonly maxGapMs = DEFAULT_MAX_GAP_MS,
    private readonly minLength = DEFAULT_MIN_LENGTH,
    private readonly mode: DecodeMode = "physical",
  ) {}

  /** Characters collected so far in the current burst. */
  get pending(): number {
    return this.buf.length;
  }

  /** Mean gap between the keys of the current burst, in ms. A reader stays
   *  far below what a person can type; `Infinity` for fewer than two keys. */
  get meanGapMs(): number {
    return this.keys > 1 ? (this.last - this.first) / (this.keys - 1) : Infinity;
  }

  /** True when a key arriving at `time` would continue the current burst. */
  continues(time: number): boolean {
    return this.buf.length > 0 && time - this.last <= this.maxGapMs;
  }

  /** Feed one keydown. Returns the scanned code when Enter ends a burst. */
  push(k: WedgeKey): string | null {
    const gap = k.time - this.last;
    this.last = k.time;
    if (gap > this.maxGapMs) {
      this.buf = "";
      this.altDigits = "";
      this.first = k.time;
      this.keys = 0;
    }
    this.keys += 1;
    if (k.altKey && !k.ctrlKey) {
      // Alt+numpad code (Alt held, digits on the numpad, Alt released).
      const digit = k.code ? NUMPAD_DIGIT.exec(k.code) : null;
      if (digit) {
        this.altDigits += digit[1];
        return null;
      }
    }
    this.flushAltCode();
    if (k.key === "Enter" || k.key === "Tab") {
      const code = this.buf;
      this.buf = "";
      return code.length >= this.minLength ? code : null;
    }
    if (k.ctrlKey && !k.altKey) {
      const ch = ctrlSeparator(k);
      if (ch) this.buf += ch;
      return null;
    }
    const ch = decodeKey(k, this.mode);
    if (ch !== undefined) this.buf += ch;
    return null;
  }

  private flushAltCode(): void {
    if (!this.altDigits) return;
    const value = Number.parseInt(this.altDigits, 10);
    this.altDigits = "";
    if (value > 0 && value < 256) this.buf += String.fromCharCode(value);
  }
}

/** Decode a recorded run of keys in one go, whatever its timing (the
 *  scanner test page). `terminated` says whether it ended in Enter / Tab. */
export function decodeBurst(keys: ReadonlyArray<WedgeKey>, mode: DecodeMode): { text: string; terminated: boolean } {
  const buffer = new WedgeBuffer(Infinity, 0, mode);
  let text: string | null = null;
  for (const key of keys) {
    const done = buffer.push(key);
    if (done !== null) text = (text ?? "") + done;
  }
  const last = keys[keys.length - 1];
  const terminated = last !== undefined && (last.key === "Enter" || last.key === "Tab");
  if (terminated) return { text: text ?? "", terminated };
  const rest = buffer.push({ key: "Enter", time: last?.time ?? 0 });
  return { text: (text ?? "") + (rest ?? ""), terminated };
}
