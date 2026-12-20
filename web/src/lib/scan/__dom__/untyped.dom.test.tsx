import { useState } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, render, screen } from "@testing-library/react";
import { resetScanHub, subscribeScans, type ScanEvent } from "../hub";
import { deliverUntypedScan } from "../untyped";

const GS = "\x1d";
const RS = "\x1e";
const LABEL = `[)>${RS}06${GS}1PLM358${GS}Q100${RS}\x04`;

let scans: ScanEvent[];
const submitted = vi.fn();

function Fields() {
  const [mpn, setMpn] = useState("");
  const [note, setNote] = useState("see ");
  const [code, setCode] = useState("kept");
  const [qty, setQty] = useState("");
  return (
    <>
      <form
        onSubmit={e => {
          e.preventDefault();
          submitted(mpn);
        }}
      >
        <input aria-label="MPN" data-scan-field="text" value={mpn} onChange={e => setMpn(e.target.value)} />
      </form>
      <form
        onSubmit={e => {
          e.preventDefault();
          submitted(`note:${note}`);
        }}
      >
        <input aria-label="Note" value={note} onChange={e => setNote(e.target.value)} />
      </form>
      <input aria-label="Code" data-scan-field="" value={code} onChange={e => setCode(e.target.value)} />
      <input aria-label="Quantity" type="number" value={qty} onChange={e => setQty(e.target.value)} />
      <output data-testid="mpn">{mpn}</output>
      <output data-testid="note">{note}</output>
      <output data-testid="code">{code}</output>
    </>
  );
}

async function scan(code: string) {
  await act(async () => {
    deliverUntypedScan(code, "serial");
    await new Promise(resolve => setTimeout(resolve, 20));
  });
}

beforeEach(() => {
  resetScanHub();
  scans = [];
  subscribeScans(event => scans.push(event));
  submitted.mockReset();
  render(<Fields />);
});
afterEach(cleanup);

describe("a scan from the serial link meets the focused field", () => {
  it("goes to the scan handlers when no field has the cursor", async () => {
    await scan("LM358DR");

    expect(scans.map(s => [s.code, s.source])).toEqual([["LM358DR", "serial"]]);
  });

  it("goes into a field that keeps scans as text, and submits its form like Enter would", async () => {
    screen.getByLabelText("MPN").focus();

    await scan("LM358DR");

    expect(screen.getByTestId("mpn").textContent).toBe("LM358DR");
    // The submit handler saw the new value, not the one before the scan.
    expect(submitted.mock.calls).toEqual([["LM358DR"]]);
    expect(scans).toEqual([]);
  });

  it("goes into any other text field at the cursor, without submitting", async () => {
    screen.getByLabelText("Note").focus();

    await scan("LM358DR");

    expect(screen.getByTestId("note").textContent).toBe("see LM358DR");
    expect(submitted).not.toHaveBeenCalled();
    expect(scans).toEqual([]);
  });

  it("leaves a field that hands scans on untouched", async () => {
    screen.getByLabelText("Code").focus();

    await scan("LM358DR");

    expect(screen.getByTestId("code").textContent).toBe("kept");
    expect(scans.map(s => s.code)).toEqual(["LM358DR"]);
  });

  it("never types a bag label or a stockManager label into a field", async () => {
    screen.getByLabelText("Note").focus();
    await scan(LABEL);
    screen.getByLabelText("MPN").focus();
    await scan("https://parts.example/c/AB12CD34");

    expect(screen.getByTestId("note").textContent).toBe("see ");
    expect(screen.getByTestId("mpn").textContent).toBe("");
    expect(submitted).not.toHaveBeenCalled();
    expect(scans.map(s => s.code)).toEqual([LABEL, "https://parts.example/c/AB12CD34"]);
  });

  it("does not try to type into a field that cannot hold text", async () => {
    screen.getByLabelText("Quantity").focus();

    await scan("LM358DR");

    expect(scans.map(s => s.code)).toEqual(["LM358DR"]);
  });
});
