/**
 * The direct (serial) scanner connection on the scanner settings page:
 * connect, see whether the scanner is reachable, and the codes that switch
 * a Tera scanner between serial and keyboard mode.
 */
import { useState } from "react";
import { toast } from "sonner";
import {
  connectSerialScanner,
  disconnectSerialScanner,
  retrySerialScanner,
  useSerialLink,
  type SerialLinkState,
} from "@/lib/scan/serialLink";
import TestCode from "./TestCode";

type ModeCode = { id: string; name: string; command: string; hint: string };

/** Setting codes of the Tera 8300 Pro and its relatives: a Code 128 that
 *  carries the command. Drawn here from the command text. */
const MODE_CODES: ModeCode[] = [
  {
    id: "spp",
    name: "Bluetooth serial",
    command: "%%SpecCodeAB",
    hint:
      "For the direct connection. The scanner then shows up as “BT Scanner SPP_…” and no longer types " +
      "into other programs.",
  },
  {
    id: "hid",
    name: "Bluetooth keyboard",
    command: "%%SpecCodeAA",
    hint: "Back to typing as a Bluetooth keyboard, in every program.",
  },
  {
    id: "receiver",
    name: "USB receiver",
    command: "%%SpecCodeA8",
    hint: "Back to typing through the 2.4 GHz USB receiver, in every program.",
  },
  {
    id: "pairing",
    name: "Pairing",
    command: "%%SpecCode99",
    hint: "Scan this after a mode code if the scanner does not show up in the computer's Bluetooth settings.",
  },
];

const DOT: Record<SerialLinkState["status"], string> = {
  unsupported: "bg-border",
  off: "bg-border",
  connecting: "bg-warning",
  waiting: "bg-warning",
  connected: "bg-success",
};

export function serialStatusText(link: SerialLinkState): string {
  switch (link.status) {
    case "unsupported":
      return "Not available in this browser";
    case "off":
      return "Not connected";
    case "connecting":
      return "Connecting…";
    case "connected":
      return "Connected";
    case "waiting":
      return "Scanner asleep or out of range";
  }
}

export function SerialStatusDot({ status }: { status: SerialLinkState["status"] }) {
  return <span className={`inline-block h-2 w-2 shrink-0 rounded-full ${DOT[status]}`} aria-hidden="true" />;
}

export default function SerialLinkCard() {
  const link = useSerialLink();
  const [shown, setShown] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const code = MODE_CODES.find(c => c.id === shown) ?? null;

  async function connect() {
    setBusy(true);
    try {
      await connectSerialScanner();
    } catch {
      toast.error("Could not open the list of scanners");
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="card p-4 space-y-3 text-sm" aria-labelledby="scanner-serial">
      <h2 id="scanner-serial" className="card-title">Direct connection</h2>
      <p className="text-muted">
        The scanner sends each scan straight to stockManager as text. A whole label arrives at once, and the
        computer&apos;s keyboard layout plays no part. Needs Chrome, Edge or another Chromium browser, and a
        scanner in Bluetooth serial (SPP) mode.
      </p>

      <div className="flex flex-wrap items-center gap-3">
        <span className="inline-flex items-center gap-2 font-medium" role="status">
          <SerialStatusDot status={link.status} />
          {serialStatusText(link)}
        </span>
        {link.status === "off" && (
          <button type="button" className="btn-primary btn-sm" disabled={busy} onClick={() => void connect()}>
            Connect scanner
          </button>
        )}
        {link.status === "waiting" && (
          <button type="button" className="btn btn-sm" onClick={retrySerialScanner}>
            Try now
          </button>
        )}
        {(link.status === "connecting" || link.status === "connected" || link.status === "waiting") && (
          <button type="button" className="btn btn-sm" onClick={disconnectSerialScanner}>
            Disconnect
          </button>
        )}
      </div>

      {link.status === "unsupported" && (
        <p className="text-muted">
          This browser cannot connect to a scanner directly. Open stockManager in Chrome or Edge on a
          computer, or use the scanner in keyboard mode.
        </p>
      )}
      {link.status === "connected" && (
        <p className="text-muted">
          Scan a barcode on any page.
          {!link.here && " Another stockManager tab holds the connection; scans go to the tab you used last."}
        </p>
      )}
      {link.status === "waiting" && (
        <p className="text-muted">
          Pull the trigger to wake the scanner. stockManager reconnects by itself and plays a tone when the
          scanner is back; scan again after that.
          {link.problem && <span className="block text-xs mt-1">Browser message: {link.problem}</span>}
        </p>
      )}

      <details>
        <summary className="cursor-pointer text-muted">Set up a Tera 8300 Pro</summary>
        <ol className="mt-2 list-decimal pl-5 space-y-1">
          <li>Show the <strong>Bluetooth serial</strong> code below and scan it once.</li>
          <li>
            In the computer&apos;s Bluetooth settings, pair the device named <strong>BT Scanner SPP_…</strong>.
            It is a separate device from the keyboard one, so it needs its own pairing.
          </li>
          <li>Click <strong>Connect scanner</strong> above and pick it from the browser&apos;s list.</li>
        </ol>
        <p className="mt-2 text-muted">
          The browser asks once per computer. After that stockManager connects by itself when you open it.
        </p>
        <div className="mt-3 flex flex-wrap gap-2">
          {MODE_CODES.map(c => (
            <button
              key={c.id}
              type="button"
              className={shown === c.id ? "btn-primary btn-sm" : "btn btn-sm"}
              aria-pressed={shown === c.id}
              onClick={() => setShown(shown === c.id ? null : c.id)}
            >
              {c.name}
            </button>
          ))}
        </div>
        {code && (
          <div className="mt-3 space-y-2">
            <TestCode text={code.command} format="Code128" label={`Scanner setting code: ${code.name}`} />
            <div className="text-muted">{code.hint}</div>
            <div className="text-xs text-muted">
              Code 128 with the text <span className="font-mono">{code.command}</span>
            </div>
          </div>
        )}
      </details>
    </section>
  );
}
