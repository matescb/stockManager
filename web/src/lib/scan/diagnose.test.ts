import { describe, expect, it } from "vitest";
import type { WedgeKey } from "@/components/scanner/keyboardWedge";
import { CHARSET_TEST, compareToExpected, LABEL_TEST, reportBurst } from "./diagnose";

const ENTER: Omit<WedgeKey, "time"> = { key: "Enter", code: "Enter" };

function timed(keys: Array<Omit<WedgeKey, "time">>, step = 8): WedgeKey[] {
  return keys.map((k, i) => ({ ...k, time: 1000 + i * step }));
}

function plain(text: string): Array<Omit<WedgeKey, "time">> {
  return [...text].map(key => ({ key, code: "" }));
}

function titles(keys: WedgeKey[], limit = 80): string[] {
  return reportBurst(keys, limit).verdicts.map(v => `${v.level}: ${v.title}`);
}

describe("reportBurst", () => {
  it("shows both what the scanner sent and what a Czech layout typed", () => {
    const report = reportBurst(
      timed([
        { key: "ě", code: "Digit2" },
        { key: "N", code: "KeyN", shiftKey: true },
        { key: "é", code: "Digit0" },
        { key: "Z", code: "KeyY", shiftKey: true },
        ENTER,
      ]),
      80,
    );
    expect(report.sent).toBe("2N0Y");
    expect(report.typed).toBe("ěNéZ");
    expect(report.terminated).toBe(true);
    expect(report.verdicts[0]).toMatchObject({ level: "ok", title: "Keyboard layout: handled" });
  });

  it("is content when the layout changes nothing and the speed fits", () => {
    expect(titles(timed([...plain("LM358DR"), ENTER]))).toEqual([
      "ok: Keyboard layout: no effect",
      "ok: Ends with Enter or Tab",
      "ok: Speed is fine (8 ms between keys on average, 8 ms at most)",
    ]);
  });

  it("flags a scanner that sends no Enter", () => {
    const report = reportBurst(timed(plain("LM358DR")), 80);
    expect(report.sent).toBe("LM358DR");
    expect(report.terminated).toBe(false);
    expect(report.verdicts.map(v => v.title)).toContain("No Enter at the end");
  });

  it("suggests a higher limit for a slow scanner", () => {
    const report = reportBurst(timed([...plain("LM358DR"), ENTER], 120), 80);
    expect(report.maxGapMs).toBe(120);
    expect(report.suggestedMaxGapMs).toBe(180);
    expect(report.verdicts.some(v => v.level === "bad" && v.title.startsWith("Too slow"))).toBe(true);
  });

  it("tells whether a distributor label kept its separators", () => {
    const withGs = timed([
      ...plain("[)>"),
      { key: "^", code: "Digit6", ctrlKey: true },
      ...plain("06"),
      { key: "]", code: "BracketRight", ctrlKey: true },
      ...plain("1PX1"),
      ENTER,
    ]);
    expect(titles(withGs)).toContain("ok: Bag label separators arrive");
    expect(titles(timed([...plain("[)>061PX1Q5"), ENTER]))).toContain("warn: Bag label separators are dropped");
  });
});

describe("self-test comparison", () => {
  it("covers every printable character and the three separators", () => {
    expect(CHARSET_TEST).toHaveLength(95);
    expect(CHARSET_TEST.startsWith(" !\"#")).toBe(true);
    expect(LABEL_TEST).toContain("\x1d");
    expect(LABEL_TEST).toContain("\x1e");
    expect(LABEL_TEST.endsWith("\x04")).toBe(true);
  });

  it("accepts an exact read and names what was misread", () => {
    expect(compareToExpected("AB12", "AB12")).toBeNull();
    expect(compareToExpected("AB+ě", "AB12")).toBe('"1" read as "+", "2" read as "ě"');
    expect(compareToExpected("06Q", "06\x1dQ")).toContain("␝ read as");
    expect(compareToExpected("AB", "AB1")).toBe('"1" read as nothing');
  });
});
