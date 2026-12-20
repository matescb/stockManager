import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";

vi.mock("@/components/scanner/TestCode", () => ({
  default: ({ label }: { label: string }) => <div data-testid="test-code">{label}</div>,
}));
vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));

import { CHARSET_TEST } from "@/lib/scan/diagnose";
import { dispatchScan, readScannerSettings, resetScanHub } from "@/lib/scan/hub";
import ScannerSettings from "../Scanner";

let clock = 5000;

function press(init: KeyboardEventInit, gap = 6) {
  clock += gap;
  const event = new KeyboardEvent("keydown", { bubbles: true, cancelable: true, ...init });
  Object.defineProperty(event, "timeStamp", { value: clock });
  document.body.dispatchEvent(event);
}

function renderPage() {
  return render(
    <MemoryRouter>
      <ScannerSettings />
    </MemoryRouter>,
  );
}

beforeEach(() => {
  localStorage.clear();
  resetScanHub();
  clock += 10_000;
});
afterEach(cleanup);

describe("scanner test page", () => {
  it("shows what the scanner sent, what the layout typed, and that it was taken as a scan", async () => {
    renderPage();
    expect(screen.getByText(/Nothing scanned yet/)).toBeTruthy();

    act(() => {
      // A US-layout scanner sending "2N0Y" to a Czech host.
      press({ key: "ě", code: "Digit2" });
      press({ key: "N", code: "KeyN", shiftKey: true });
      press({ key: "é", code: "Digit0" });
      press({ key: "Z", code: "KeyY", shiftKey: true });
      press({ key: "Enter", code: "Enter" });
    });

    await waitFor(() => expect(screen.getByTestId("scan-sent").textContent).toBe("2N0Y"), { timeout: 2000 });
    expect(screen.getByText("ěNéZ")).toBeTruthy();
    expect(screen.getByText("Keyboard layout: handled")).toBeTruthy();
    expect(screen.getByText("Ends with Enter or Tab")).toBeTruthy();
    expect(screen.getByText("Recognised as a scan")).toBeTruthy();
  });

  it("offers to raise the limit for a slow scanner and applies it", async () => {
    renderPage();
    act(() => {
      for (const ch of "LM358DR") press({ key: ch, code: "" }, 130);
      press({ key: "Enter", code: "Enter" }, 130);
    });
    const raise = await screen.findByRole("button", { name: "Raise the limit to 200 ms" }, { timeout: 2000 });
    expect(screen.getByText("Not recognised as a scan")).toBeTruthy();
    fireEvent.click(raise);
    expect(readScannerSettings().maxGapMs).toBe(200);
    expect((screen.getByLabelText(/Longest pause/) as HTMLInputElement).value).toBe("200");
  });

  it("marks a test code as read correctly, or says what was misread", async () => {
    renderPage();
    expect(screen.getAllByTestId("test-code")).toHaveLength(3);
    await act(async () => {
      dispatchScan(CHARSET_TEST);
      await new Promise(r => setTimeout(r, 10));
    });
    expect(screen.getAllByText("Read correctly.")).toHaveLength(2);

    await act(async () => {
      dispatchScan(CHARSET_TEST.replace("2", "ě"));
      await new Promise(r => setTimeout(r, 10));
    });
    expect(screen.getAllByText('Wrong: "2" read as "ě"')).toHaveLength(2);
  });

  it("remembers the reading mode for this browser", () => {
    renderPage();
    fireEvent.change(screen.getByLabelText("Read characters"), { target: { value: "typed" } });
    expect(readScannerSettings().decode).toBe("typed");
  });
  it("shows a scan from the direct connection without judging keys, and copies it raw", async () => {
    const writeText = vi.fn(async () => undefined);
    Object.defineProperty(navigator, "clipboard", { value: { writeText }, configurable: true });
    renderPage();
    const label = "[)>\x1e06\x1d1PLM358\x1dQ100\x1e\x04";

    await act(async () => {
      dispatchScan(label, "serial");
      await new Promise(r => setTimeout(r, 10));
    });

    expect(screen.getByTestId("scan-sent").textContent).toBe("[)>␞06␝1PLM358␝Q100␞␄");
    expect(screen.getByText("Received over the direct connection")).toBeTruthy();
    expect(screen.getByText("Bag label separators arrive")).toBeTruthy();
    expect(screen.queryByText(/Speed is fine/)).toBeNull();
    expect(screen.queryByText("Not recognised as a scan")).toBeNull();

    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: /Copy raw scan/ }));
    });
    expect(writeText).toHaveBeenCalledWith(JSON.stringify(label));
  });

  it("goes back to judging keys when the next scan is typed", async () => {
    renderPage();
    await act(async () => {
      dispatchScan("SERIAL-SCAN", "serial");
      await new Promise(r => setTimeout(r, 10));
    });
    expect(screen.getByText("Received over the direct connection")).toBeTruthy();

    act(() => {
      press({ key: "A", code: "KeyA", shiftKey: true });
      press({ key: "B", code: "KeyB", shiftKey: true });
      press({ key: "1", code: "Digit1" });
      press({ key: "2", code: "Digit2" });
      press({ key: "Enter", code: "Enter" });
    });

    await waitFor(() => expect(screen.getByTestId("scan-sent").textContent).toBe("AB12"), { timeout: 2000 });
    expect(screen.queryByText("Received over the direct connection")).toBeNull();
  });
});
