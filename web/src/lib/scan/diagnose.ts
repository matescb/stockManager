/**
 * Judge one recorded burst of keys from a hand scanner (the scanner test
 * page): what the scanner sent, what the host keyboard layout made of it,
 * how fast it came, and what — if anything — needs changing.
 */
import { decodeBurst, type WedgeKey } from "@/components/scanner/keyboardWedge";
import { hasBagHeader, hasSeparators } from "./resolve";

export type Verdict = { level: "ok" | "warn" | "bad"; title: string; detail: string };

export type BurstReport = {
  /** The scan as the scanner sent it (physical keys). */
  sent: string;
  /** The scan as the host keyboard layout typed it. */
  typed: string;
  keys: number;
  maxGapMs: number;
  meanGapMs: number;
  terminated: boolean;
  verdicts: Verdict[];
  /** A gap limit that fits this scanner, when the current one is too tight. */
  suggestedMaxGapMs: number | null;
};

/** For a distributor label: whether its field separators came through. */
function separatorVerdict(text: string): Verdict | null {
  if (!hasBagHeader(text)) return null;
  if (hasSeparators(text)) {
    return {
      level: "ok",
      title: "Bag label separators arrive",
      detail: "The field separators of the distributor label came through, so its fields are read exactly.",
    };
  }
  return {
    level: "warn",
    title: "Bag label separators are dropped",
    detail:
      "This is a distributor label, but the scanner left out its field separators. The app works the " +
      "fields out without them; a rescan of the same bag still matches. If the scanner has a setting to " +
      "send control characters, turn it on.",
  };
}

function gaps(keys: ReadonlyArray<WedgeKey>): number[] {
  return keys.slice(1).map((k, i) => k.time - keys[i].time);
}

export function reportBurst(keys: ReadonlyArray<WedgeKey>, currentMaxGapMs: number): BurstReport {
  const sent = decodeBurst(keys, "physical");
  const typed = decodeBurst(keys, "typed");
  const between = gaps(keys);
  const maxGapMs = between.length ? Math.round(Math.max(...between)) : 0;
  const meanGapMs = between.length ? Math.round(between.reduce((a, b) => a + b, 0) / between.length) : 0;
  const verdicts: Verdict[] = [];
  let suggestedMaxGapMs: number | null = null;

  if (sent.text === typed.text) {
    verdicts.push({
      level: "ok",
      title: "Keyboard layout: no effect",
      detail: "Your keyboard layout types this scan exactly as the scanner sent it.",
    });
  } else {
    verdicts.push({
      level: "ok",
      title: "Keyboard layout: handled",
      detail:
        "Your keyboard layout would type this scan differently. stockManager reads the scanner's keys " +
        "directly, so the scan is correct here. Other programs will see the layout's version.",
    });
  }

  if (sent.terminated) {
    verdicts.push({ level: "ok", title: "Ends with Enter or Tab", detail: "The scanner marks the end of each scan." });
  } else {
    verdicts.push({
      level: "bad",
      title: "No Enter at the end",
      detail:
        "The scanner did not send Enter (or Tab) after the code, so the app cannot tell where a scan ends. " +
        "Set the scanner's suffix to Carriage Return.",
    });
  }

  const separators = separatorVerdict(sent.text);
  if (separators) verdicts.push(separators);

  if (between.length) {
    if (maxGapMs > currentMaxGapMs) {
      suggestedMaxGapMs = Math.min(500, Math.ceil((maxGapMs * 1.5) / 10) * 10);
      verdicts.push({
        level: "bad",
        title: `Too slow for the current limit (${maxGapMs} ms between keys)`,
        detail:
          `Keys arrived up to ${maxGapMs} ms apart; the app treats a gap over ${currentMaxGapMs} ms as the ` +
          `end of a scan, so this one was cut. Raise the limit to ${suggestedMaxGapMs} ms.`,
      });
    } else {
      verdicts.push({
        level: "ok",
        title: `Speed is fine (${meanGapMs} ms between keys on average, ${maxGapMs} ms at most)`,
        detail: `The limit is ${currentMaxGapMs} ms.`,
      });
    }
  }

  return { sent: sent.text, typed: typed.text, keys: keys.length, maxGapMs, meanGapMs, terminated: sent.terminated, verdicts, suggestedMaxGapMs };
}

/** What there is to say about a scan that came over the serial link. Speed
 *  and keyboard layout are not in play there, so this is short. */
export function reportSerialScan(code: string): Verdict[] {
  const verdicts: Verdict[] = [
    {
      level: "ok",
      title: "Received over the direct connection",
      detail:
        "The whole scan arrived at once, as text. The keyboard layout and the pause limit below do not apply.",
    },
  ];
  const separators = separatorVerdict(code);
  if (separators) verdicts.push(separators);
  return verdicts;
}

/** Every printable ASCII character, in order: one scan proves every key. */
export const CHARSET_TEST = Array.from({ length: 95 }, (_, i) => String.fromCharCode(0x20 + i)).join("");

/** A made-up distributor label with all three control separators. */
export const LABEL_TEST = "[)>\x1e06\x1d1PSCANNER-TEST-123\x1dQ100\x1d1TLOT42\x1e\x04";

/** What went wrong in a self-test scan, or null when it is exact. */
export function compareToExpected(got: string, expected: string): string | null {
  if (got === expected) return null;
  const wrong: string[] = [];
  const length = Math.max(got.length, expected.length);
  for (let i = 0; i < length && wrong.length < 8; i += 1) {
    if (got[i] !== expected[i]) wrong.push(`${show(expected[i])} read as ${show(got[i])}`);
  }
  return wrong.join(", ");
}

function show(ch: string | undefined): string {
  if (ch === undefined) return "nothing";
  if (ch === " ") return "space";
  const code = ch.charCodeAt(0);
  return code < 0x20 ? String.fromCharCode(0x2400 + code) : `"${ch}"`;
}
