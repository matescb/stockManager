/**
 * Scanner setup and test (`/settings/scanner`).
 *
 * A scanner on the direct (serial) connection just works, and the card at
 * the top connects it. The rest of the page is for a scanner in keyboard
 * mode, where whether it works comes down to four
 * things nobody can see: which keys it sends, what the keyboard layout
 * makes of them, how fast they arrive, and whether a scan ends with Enter.
 * This page shows all four for the last scan, says in plain words what (if
 * anything) to change, and offers codes on screen that prove every key.
 *
 * While the page is open it takes the scans itself (`useScanHandler`), so
 * a test scan is inspected here instead of opening what it names.
 */
import { useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { CheckCircle2, CircleAlert, Copy, XCircle } from "lucide-react";
import { toast } from "sonner";
import SerialLinkCard from "@/components/scanner/SerialLinkCard";
import TestCode from "@/components/scanner/TestCode";
import type { DecodeMode } from "@/components/scanner/keyboardWedge";
import {
  CHARSET_TEST,
  compareToExpected,
  LABEL_TEST,
  reportBurst,
  reportSerialScan,
  type BurstReport,
  type Verdict,
} from "@/lib/scan/diagnose";
import { printableScan } from "@/lib/scan/history";
import {
  readScannerSettings,
  subscribeKeys,
  subscribeScans,
  writeScannerSettings,
  type KeyTap,
} from "@/lib/scan/hub";
import { useScanHandler } from "@/lib/scan/useScanHandler";

/** Keys this far apart belong to different scans, however slow the scanner. */
const BURST_IDLE_MS = 400;
const MIN_BURST_KEYS = 3;

type SelfTest = { name: string; expected: string; format: "DataMatrix" | "QRCode"; hint: string };

const SELF_TESTS: SelfTest[] = [
  {
    name: "Every character (Data Matrix)",
    expected: CHARSET_TEST,
    format: "DataMatrix",
    hint: "All 95 printable characters. Proves every key arrives as the right character.",
  },
  {
    name: "Every character (QR)",
    expected: CHARSET_TEST,
    format: "QRCode",
    hint: "The same text as a QR code, like the stickers stockManager prints for bags and boxes.",
  },
  {
    name: "Distributor label",
    expected: LABEL_TEST,
    format: "DataMatrix",
    hint: "A made-up bag label with its field separators. Shows whether the scanner sends them.",
  },
];

const ICON = { ok: CheckCircle2, warn: CircleAlert, bad: XCircle } as const;
const TONE = { ok: "text-success", warn: "text-warning", bad: "text-danger" } as const;

function VerdictRow({ verdict }: { verdict: Verdict }) {
  const Icon = ICON[verdict.level];
  return (
    <li className="flex items-start gap-2">
      <Icon size={16} className={`${TONE[verdict.level]} shrink-0 mt-0.5`} aria-hidden="true" />
      <div>
        <div className="font-medium">{verdict.title}</div>
        <div className="text-muted">{verdict.detail}</div>
      </div>
    </li>
  );
}

function modifiers(k: KeyTap): string {
  return [k.shiftKey && "Shift", k.ctrlKey && "Ctrl", k.altKey && "Alt"].filter(Boolean).join("+");
}

export default function ScannerSettings() {
  const [settings, setSettings] = useState(readScannerSettings);
  const [report, setReport] = useState<BurstReport | null>(null);
  const [keys, setKeys] = useState<KeyTap[]>([]);
  const [received, setReceived] = useState<{ code: string; at: number } | null>(null);
  const [passed, setPassed] = useState<Record<string, string | null>>({});
  /** The last scan, when it came over the direct connection (no keys to judge). */
  const [serialScan, setSerialScan] = useState<string | null>(null);
  const burst = useRef<KeyTap[]>([]);
  const maxGap = useRef(settings.maxGapMs);
  maxGap.current = settings.maxGapMs;

  // Record every key, and judge a run once the keyboard has gone quiet.
  useEffect(() => {
    let timer: ReturnType<typeof setTimeout> | undefined;
    const finish = () => {
      const recorded = burst.current;
      burst.current = [];
      if (recorded.length < MIN_BURST_KEYS) return;
      setKeys(recorded);
      setReport(reportBurst(recorded, maxGap.current));
      setSerialScan(null);
    };
    const stop = subscribeKeys(tap => {
      clearTimeout(timer);
      burst.current.push(tap);
      timer = setTimeout(finish, BURST_IDLE_MS);
    });
    return () => {
      clearTimeout(timer);
      stop();
    };
  }, []);

  // A scan from the direct connection has no keys to judge.
  useEffect(
    () =>
      subscribeScans(event => {
        if (event.source === "serial") setSerialScan(event.code);
      }),
    [],
  );

  useScanHandler(code => {
    setReceived({ code, at: Date.now() });
    setPassed(prev => {
      const next = { ...prev };
      for (const test of SELF_TESTS) {
        // A scan is checked against the test it most plausibly is.
        const isLabel = code.startsWith("[)>");
        if (isLabel !== test.expected.startsWith("[)>")) continue;
        if (!isLabel && code.length < 60) continue;
        next[test.expected] = compareToExpected(code, test.expected);
      }
      return next;
    });
  });

  function update(next: Partial<{ maxGapMs: number; decode: DecodeMode }>) {
    writeScannerSettings(next);
    setSettings(readScannerSettings());
  }

  async function copyRaw(text: string) {
    try {
      // As a JSON string: control characters survive as \u001d and so on.
      await navigator.clipboard.writeText(JSON.stringify(text));
      toast.success("Raw scan copied");
    } catch {
      toast.error("Could not copy. Select the text and copy it by hand.");
    }
  }

  const seenAsScan = report !== null && received !== null && received.code === report.sent;

  return (
    <div className="max-w-3xl space-y-4">
      <div>
        <h1 className="page-title">Scanner setup and test</h1>
        <p className="text-sm text-muted mt-1">
          For a USB or Bluetooth hand scanner. Connect it directly below, or use it in keyboard mode. Scan
          anything while this page is open: it shows what arrived and what to change. See <Link to="/help/hand-scanner" className="text-accent hover:underline">the
          hand scanner guide</Link> for the settings to put into the scanner itself.
        </p>
      </div>

      <SerialLinkCard />

      <section className="card p-4 space-y-3 text-sm" aria-labelledby="scanner-live">
        <h2 id="scanner-live" className="card-title">Last scan</h2>
        {serialScan !== null ? (
          <>
            <dl>
              <dt className="label">The scanner sent</dt>
              <dd className="font-mono break-all" data-testid="scan-sent">{printableScan(serialScan, 400)}</dd>
            </dl>
            <ul className="space-y-2">
              {reportSerialScan(serialScan).map(verdict => (
                <VerdictRow key={verdict.title} verdict={verdict} />
              ))}
            </ul>
            <button
              type="button"
              className="btn btn-sm inline-flex items-center gap-1"
              onClick={() => void copyRaw(serialScan)}
            >
              <Copy size={14} />
              Copy raw scan
            </button>
          </>
        ) : report === null ? (
          <p className="text-muted">
            Nothing scanned yet. Click an empty part of this page, then scan any barcode or one of the test
            codes below.
          </p>
        ) : (
          <>
            <dl className="space-y-2">
              <div>
                <dt className="label">The scanner sent</dt>
                <dd className="font-mono break-all" data-testid="scan-sent">{printableScan(report.sent, 400)}</dd>
              </div>
              {report.typed !== report.sent && (
                <div>
                  <dt className="label">Your keyboard layout typed</dt>
                  <dd className="font-mono break-all text-muted">{printableScan(report.typed, 400)}</dd>
                </div>
              )}
            </dl>
            <ul className="space-y-2">
              {report.verdicts.map(verdict => (
                <VerdictRow key={verdict.title} verdict={verdict} />
              ))}
              <VerdictRow
                verdict={
                  seenAsScan
                    ? { level: "ok", title: "Recognised as a scan", detail: "The app received exactly this text." }
                    : {
                        level: "bad",
                        title: "Not recognised as a scan",
                        detail:
                          "The app did not take this as one scan: it was too slow, had no Enter at the end, " +
                          "or was typed into a text field.",
                      }
                }
              />
            </ul>
            <div className="flex flex-wrap gap-2">
              {report.suggestedMaxGapMs !== null && (
                <button
                  type="button"
                  className="btn-primary btn-sm"
                  onClick={() => update({ maxGapMs: report.suggestedMaxGapMs ?? settings.maxGapMs })}
                >
                  Raise the limit to {report.suggestedMaxGapMs} ms
                </button>
              )}
              <button type="button" className="btn btn-sm inline-flex items-center gap-1" onClick={() => void copyRaw(report.sent)}>
                <Copy size={14} />
                Copy raw scan
              </button>
            </div>
            <details>
              <summary className="cursor-pointer text-muted">Keys ({keys.length})</summary>
              <div className="mt-2 max-h-64 overflow-auto">
                <table className="table text-xs">
                  <thead>
                    <tr>
                      <th>#</th>
                      <th>Typed</th>
                      <th>Physical key</th>
                      <th>Held</th>
                      <th>Gap (ms)</th>
                    </tr>
                  </thead>
                  <tbody>
                    {keys.map((k, i) => (
                      <tr key={`${i}-${k.time}`}>
                        <td>{i + 1}</td>
                        <td className="font-mono">{k.key}</td>
                        <td className="font-mono">{k.code}</td>
                        <td>{modifiers(k)}</td>
                        <td className="tabular-nums">{i === 0 ? "" : Math.round(k.time - keys[i - 1].time)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </details>
          </>
        )}
      </section>

      <section className="card p-4 space-y-3 text-sm" aria-labelledby="scanner-selftest">
        <h2 id="scanner-selftest" className="card-title">Test codes</h2>
        <p className="text-muted">Scan each code from the screen. The result appears under it.</p>
        <div className="grid gap-4 sm:grid-cols-3">
          {SELF_TESTS.map(test => {
            const result = passed[test.expected];
            return (
              <div key={test.name} className="space-y-2">
                <TestCode text={test.expected} format={test.format} label={`Test code: ${test.name}`} />
                <div className="font-medium">{test.name}</div>
                <div className="text-xs text-muted">{test.hint}</div>
                {result === null && <div className="text-success">Read correctly.</div>}
                {typeof result === "string" && <div className="text-danger">Wrong: {result}</div>}
              </div>
            );
          })}
        </div>
      </section>

      <section className="card p-4 space-y-3 text-sm" aria-labelledby="scanner-settings">
        <h2 id="scanner-settings" className="card-title">Keyboard mode settings for this browser</h2>
        <div className="flex flex-wrap items-end gap-4">
          <div>
            <label className="label" htmlFor="scanner-max-gap">Longest pause inside one scan (ms)</label>
            <input
              id="scanner-max-gap"
              type="number"
              className="input w-32"
              min={20}
              max={500}
              step={10}
              value={settings.maxGapMs}
              onChange={e => {
                const value = Number(e.target.value);
                if (Number.isFinite(value) && value >= 20 && value <= 500) update({ maxGapMs: value });
              }}
            />
          </div>
          <div>
            <label className="label" htmlFor="scanner-decode">Read characters</label>
            <select
              id="scanner-decode"
              className="input"
              value={settings.decode}
              onChange={e => update({ decode: e.target.value === "typed" ? "typed" : "physical" })}
            >
              <option value="physical">From the scanner&apos;s keys (scanner set to US layout)</option>
              <option value="typed">As my keyboard layout types them</option>
            </select>
          </div>
        </div>
        <p className="text-xs text-muted">
          Leave the scanner on its US keyboard setting and keep the first option: scans are then correct
          whatever layout the computer uses. Choose the second only for a scanner set to the same layout as
          this computer.
        </p>
      </section>
    </div>
  );
}
