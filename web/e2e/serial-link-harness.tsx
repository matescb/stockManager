import React, { useEffect, useState } from "react";
import ReactDOM from "react-dom/client";
import {
  connectSerialScanner,
  disconnectSerialScanner,
  startSerialLink,
  useSerialLink,
} from "../src/lib/scan/serialLink";
import { useScanHandler } from "../src/lib/scan/useScanHandler";
import "../src/index.css";

/** Stands in for one stockManager tab: the link's state and the scans this
 *  tab was given. `serial-link.spec.ts` opens several of these. */
function Harness() {
  const link = useSerialLink();
  const [scans, setScans] = useState<string[]>([]);
  useEffect(() => startSerialLink(), []);
  useScanHandler(code => setScans(prev => [...prev, code]));

  return (
    <main className="p-4 space-y-3">
      <output data-testid="status">{link.status}</output>
      <output data-testid="here">{String(link.here)}</output>
      <button type="button" className="btn" onClick={() => void connectSerialScanner()}>Connect</button>
      <button type="button" className="btn" onClick={disconnectSerialScanner}>Disconnect</button>
      <ul data-testid="scans">{scans.map((s, i) => <li key={i}>{s}</li>)}</ul>
    </main>
  );
}

ReactDOM.createRoot(document.getElementById("root") as HTMLElement).render(
  <React.StrictMode>
    <Harness />
  </React.StrictMode>,
);
