import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes, useLocation, useNavigate } from "react-router-dom";

const resolve = vi.hoisted(() => ({ resolveScan: vi.fn() }));
vi.mock("@/lib/scan/resolve", () => resolve);
vi.mock("@/lib/api", () => ({ ApiError: class ApiError extends Error { userMessage = "Server said no"; } }));
const toast = vi.hoisted(() => ({ success: vi.fn(), error: vi.fn() }));
vi.mock("sonner", () => ({ toast }));
const sounds = vi.hoisted(() => ({
  playScanSound: vi.fn(),
  isScanSoundMuted: vi.fn(() => false),
  setScanSoundMuted: vi.fn(),
  primeScanAudio: () => () => {},
}));
vi.mock("../scanSounds", () => sounds);

import { ApiError } from "@/lib/api";
import { dispatchScan, raiseScanBarrier, reserveScanScope, resetScanHub } from "@/lib/scan/hub";
import { clearScanHistory } from "@/lib/scan/history";
import { useScanHandler } from "@/lib/scan/useScanHandler";
import { ScannerMenu, useGlobalScan } from "../GlobalScan";

function Shell() {
  useGlobalScan();
  const location = useLocation();
  return (
    <>
      <ScannerMenu />
      <div data-testid="where">{location.pathname}</div>
      <div data-testid="state">{JSON.stringify(location.state)}</div>
    </>
  );
}

function renderShell(extra?: React.ReactNode) {
  return render(
    <MemoryRouter initialEntries={["/parts"]}>
      <Routes>
        <Route path="*" element={<><Shell />{extra}</>} />
      </Routes>
    </MemoryRouter>,
  );
}

async function scan(code: string) {
  await act(async () => {
    dispatchScan(code);
    await new Promise(r => setTimeout(r, 10));
  });
}

beforeEach(() => {
  resetScanHub();
  clearScanHistory();
  vi.clearAllMocks();
});
afterEach(cleanup);

describe("the default scan action", () => {
  it("opens what the scan names, with a sound and the object's name", async () => {
    resolve.resolveScan.mockResolvedValue({ kind: "object", path: "/storage/box-1/info", label: "Box 3", entityType: "storage_location" });
    renderShell();
    await scan("AB12CD34");
    expect(screen.getByTestId("where").textContent).toBe("/storage/box-1/info");
    expect(sounds.playScanSound).toHaveBeenCalledWith("success");
    expect(toast.success).toHaveBeenCalledWith("Box 3", expect.anything());
  });

  it("offers Search and Add part for a scan nothing matches", async () => {
    resolve.resolveScan.mockResolvedValue({ kind: "unknown", text: "LM358DR", bag: null });
    const opened = vi.fn();
    window.addEventListener("stockmgr:openCommandPalette", opened);
    renderShell();
    await scan("LM358DR");
    expect(screen.getByTestId("where").textContent).toBe("/parts");
    expect(sounds.playScanSound).toHaveBeenCalledWith("error");
    const [title, options] = toast.error.mock.calls[0];
    expect(title).toBe("Nothing here matches that scan");
    expect(options.description).toBe("LM358DR");

    act(() => options.action.onClick());
    expect((opened.mock.calls[0][0] as CustomEvent).detail).toEqual({ query: "LM358DR" });

    act(() => options.cancel.onClick());
    expect(screen.getByTestId("where").textContent).toBe("/parts/scan-import");
    expect(screen.getByTestId("state").textContent).toBe('{"queuedScan":"LM358DR"}');
    window.removeEventListener("stockmgr:openCommandPalette", opened);
  });

  it("reports a failed lookup instead of navigating", async () => {
    resolve.resolveScan.mockRejectedValueOnce(new ApiError(503, null, "down"));
    renderShell();
    await scan("AB12CD34");
    expect(toast.error).toHaveBeenCalledWith("Server said no");
    expect(screen.getByTestId("where").textContent).toBe("/parts");
  });

  it("does not navigate under a dialog that opened while the lookup was running", async () => {
    let answer: (target: unknown) => void = () => {};
    resolve.resolveScan.mockReturnValueOnce(new Promise(r => (answer = r)));
    renderShell();
    await scan("AB12CD34");
    const release = raiseScanBarrier(reserveScanScope());
    await act(async () => {
      answer({ kind: "object", path: "/storage/box-1/info", label: "Box 3", entityType: "storage_location" });
      await new Promise(r => setTimeout(r, 10));
    });
    expect(screen.getByTestId("where").textContent).toBe("/parts");
    expect(toast.error).toHaveBeenCalledWith("Close the dialog first", expect.anything());
    release();
  });

  it("does not pull someone back who moved to another page during the lookup", async () => {
    let answer: (target: unknown) => void = () => {};
    resolve.resolveScan.mockReturnValueOnce(new Promise(r => (answer = r)));
    function Leave() {
      const navigate = useNavigate();
      return <button onClick={() => navigate("/orders")}>Leave</button>;
    }
    renderShell(<Leave />);
    await scan("AB12CD34");
    act(() => screen.getByRole("button", { name: "Leave" }).click());
    await act(async () => {
      answer({ kind: "object", path: "/storage/box-1/info", label: "Box 3", entityType: "storage_location" });
      await new Promise(r => setTimeout(r, 10));
    });
    expect(screen.getByTestId("where").textContent).toBe("/orders");
    expect(toast.success).not.toHaveBeenCalled();
  });

  it("closes the search palette when a page takes a scan typed into it", async () => {
    const closed = vi.fn();
    window.addEventListener("stockmgr:closeCommandPalette", closed);
    function Page() {
      useScanHandler(() => {}, { layer: "panel" });
      return null;
    }
    renderShell(<Page />);
    await scan("AB12CD34");
    expect(closed).toHaveBeenCalledOnce();
    window.removeEventListener("stockmgr:closeCommandPalette", closed);
  });

  it("leaves the scan to a page that handles scans itself", async () => {
    const page = vi.fn();
    function Page() {
      useScanHandler(page, { layer: "panel" });
      return null;
    }
    renderShell(<Page />);
    await scan("AB12CD34");
    expect(page).toHaveBeenCalledWith("AB12CD34");
    expect(resolve.resolveScan).not.toHaveBeenCalled();
  });

  it("says why nothing happened when a dialog is in the way", async () => {
    renderShell();
    const release = raiseScanBarrier(reserveScanScope());
    await scan("AB12CD34");
    expect(resolve.resolveScan).not.toHaveBeenCalled();
    expect(toast.error).toHaveBeenCalledWith("Close the dialog first", expect.anything());
    release();
  });
});

describe("the Scanner menu", () => {
  it("lists recent scans with what they turned out to be", async () => {
    resolve.resolveScan.mockResolvedValue({ kind: "part", path: "/parts/p-1/info", label: "LM358 op-amp", entityType: "part" });
    renderShell();
    await scan("LM358DR");
    act(() => screen.getByRole("button", { name: "Scanner" }).click());
    const link = await screen.findByRole("link", { name: "LM358 op-amp" });
    expect(link.getAttribute("href")).toBe("/parts/p-1/info");
    expect(screen.getByText("LM358DR")).toBeTruthy();
    expect(screen.getByRole("link", { name: "Scanner setup and test" }).getAttribute("href")).toBe("/settings/scanner");
  });

  it("toggles the scan sounds", async () => {
    renderShell();
    act(() => screen.getByRole("button", { name: "Scanner" }).click());
    act(() => screen.getByRole("button", { name: /Sound on/ }).click());
    expect(sounds.setScanSoundMuted).toHaveBeenCalledWith(true);
    await waitFor(() => expect(screen.getByRole("button", { name: /Muted/ })).toBeTruthy());
  });
});
