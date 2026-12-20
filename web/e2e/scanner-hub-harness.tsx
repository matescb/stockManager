import React, { useEffect, useState } from "react";
import ReactDOM from "react-dom/client";
import { Modal } from "../src/components/Modal";
import { subscribeScans } from "../src/lib/scan/hub";
import { useScanHandler } from "../src/lib/scan/useScanHandler";
import "../src/index.css";

/** Stands in for a page: every way a scan can meet the DOM, with the
 *  React state behind each field shown so a test can read it. */
function Harness() {
  const [scans, setScans] = useState<string[]>([]);
  const [blocked, setBlocked] = useState(0);
  const [route, setRoute] = useState("kept");
  const [text, setText] = useState("MPN ");
  const [plain, setPlain] = useState("");
  const [submitted, setSubmitted] = useState<string[]>([]);
  const [clicks, setClicks] = useState(0);
  const [rowKeys, setRowKeys] = useState(0);
  const [open, setOpen] = useState(false);

  useScanHandler(code => setScans(prev => [...prev, code]));
  useEffect(() => subscribeScans(e => e.takenBy === "blocked" && setBlocked(n => n + 1)), []);

  return (
    <main className="p-4 space-y-3">
      <ul data-testid="scans">{scans.map((s, i) => <li key={i}>{s}</li>)}</ul>
      <output data-testid="blocked">{blocked}</output>

      <form onSubmit={e => { e.preventDefault(); setSubmitted(prev => [...prev, `route:${route}`]); }}>
        <input aria-label="Route field" data-scan-field="" className="input" value={route} onChange={e => setRoute(e.target.value)} />
        <output data-testid="route-state">{route}</output>
      </form>
      <form onSubmit={e => { e.preventDefault(); setSubmitted(prev => [...prev, `text:${text}`]); }}>
        <input aria-label="Text field" data-scan-field="text" className="input" value={text} onChange={e => setText(e.target.value)} />
        <output data-testid="text-state">{text}</output>
      </form>
      <input aria-label="Plain field" className="input" value={plain} onChange={e => setPlain(e.target.value)} />
      <ul data-testid="submitted">{submitted.map((s, i) => <li key={i}>{s}</li>)}</ul>

      <button type="button" className="btn" onClick={() => setClicks(n => n + 1)}>Clicked {clicks}</button>
      <div
        role="row"
        tabIndex={0}
        data-testid="row"
        onKeyDown={e => { if (e.key === "Enter" || e.key === " ") setRowKeys(n => n + 1); }}
      >
        Row activated {rowKeys}
      </div>

      <button type="button" className="btn" onClick={() => setOpen(true)}>Open dialog</button>
      <Modal open={open} onClose={() => setOpen(false)} title="Confirm" size="sm">
        <div className="p-4">
          <button type="button" className="btn" onClick={() => setOpen(false)}>Close dialog</button>
        </div>
      </Modal>
    </main>
  );
}

ReactDOM.createRoot(document.getElementById("root") as HTMLElement).render(
  <React.StrictMode>
    <Harness />
  </React.StrictMode>,
);
