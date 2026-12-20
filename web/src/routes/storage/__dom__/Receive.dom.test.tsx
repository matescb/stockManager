/**
 * The Receive page: a box label opens that box's intake, bags scanned
 * before a box wait and travel with the navigation, and anything that is
 * neither is refused without leaving the page.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter, Route, Routes, useLocation } from "react-router-dom";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";

const resolve = vi.hoisted(() => ({ resolveScan: vi.fn() }));
vi.mock("@/lib/scan/resolve", () => resolve);
const apiGet = vi.hoisted(() => vi.fn());
vi.mock("@/lib/api", () => ({
  api: { get: apiGet },
  ApiError: class ApiError extends Error { userMessage = "Server said no"; },
}));
vi.mock("@/lib/auth", () => ({ useAuth: () => ({ workspaceId: "ws-1" }) }));
const toast = vi.hoisted(() => ({ success: vi.fn(), error: vi.fn(), info: vi.fn() }));
vi.mock("sonner", () => ({ toast }));
const sounds = vi.hoisted(() => ({ playScanSound: vi.fn(), primeScanAudio: () => () => {} }));
vi.mock("@/components/scanner/scanSounds", () => sounds);

import { dispatchScan, resetScanHub } from "@/lib/scan/hub";
import { clearScanHistory } from "@/lib/scan/history";
import { useScanHandler } from "@/lib/scan/useScanHandler";
import { loadHeld, saveHeld } from "../boxScan/heldScans";
import Receive from "../Receive";

const BOX = { kind: "object", path: "/storage/box-1/info", label: "Box 3", entityType: "storage_location", entityId: "box-1", code: "BBBB2222" };
const BAG = { kind: "bag", path: "/lots/l1/info", label: "LM358 — Lot AAA", entityType: "lot", entityId: "l1" };
const BLANK = { kind: "blank_code", path: "/c/AB3Q7K2M", label: "Blank sticker AB3Q7K2M", code: "AB3Q7K2M" };

function Where() {
  const location = useLocation();
  return (
    <>
      <div data-testid="where">{location.pathname}</div>
      <div data-testid="state">{JSON.stringify(location.state)}</div>
    </>
  );
}

/** Stands in for the intake page: takes the scans delivered once it is up. */
const intakeScans: string[] = [];
function IntakeStub() {
  useScanHandler(code => void intakeScans.push(code), { layer: "panel" });
  return <div>intake</div>;
}

let queryClient: QueryClient;
function mount() {
  queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={queryClient}>
      <MemoryRouter initialEntries={["/receive"]}>
        <Where />
        <Routes>
          <Route path="/receive" element={<Receive />} />
          <Route path="/storage/:storageId/intake" element={<IntakeStub />} />
          <Route path="*" element={<div>elsewhere</div>} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

const BOXES = [{ id: "box-1", name: "Box 3", archived_at: null }, { id: "box-2", name: "Reel shelf", archived_at: null }];
/** `GET /storage` lists the boxes, `GET /storage/{id}` is one of them. */
function serveBoxes(one: (id: string) => Promise<unknown> = id => Promise.resolve(BOXES.find(b => b.id === id))) {
  apiGet.mockImplementation((url: string) =>
    url === "/storage" ? Promise.resolve(BOXES) : one(url.replace("/storage/", "")),
  );
}

async function scan(code: string) {
  await act(async () => {
    dispatchScan(code);
    await new Promise(r => setTimeout(r, 10));
  });
}

const where = () => screen.getByTestId("where").textContent;
const state = () => JSON.parse(screen.getByTestId("state").textContent || "null");
const heldLabels = () => screen.queryAllByTestId("held-bag").map(li => li.textContent);

beforeEach(() => {
  resetScanHub();
  clearScanHistory();
  vi.clearAllMocks();
  // Also drops answers a previous test queued and did not use.
  resolve.resolveScan.mockReset();
  sessionStorage.clear();
  intakeScans.length = 0;
  serveBoxes();
});
afterEach(cleanup);

describe("Receive", () => {
  it("opens the intake page of a scanned box", async () => {
    resolve.resolveScan.mockResolvedValue(BOX);
    mount();
    await scan("BBBB2222");
    expect(where()).toBe("/storage/box-1/intake");
    expect(state()).toBeNull();
    expect(sounds.playScanSound).toHaveBeenCalledWith("success");
  });

  it("loads the box before it leaves, and holds the next scan until the intake page is up", async () => {
    // The storage layout shows only "Loading…" until it has the box. A bag
    // scanned in that gap used to reach the default action and open its lot.
    let deliver: (box: unknown) => void = () => {};
    serveBoxes(() => new Promise(done => { deliver = done; }));
    resolve.resolveScan.mockResolvedValue(BOX);
    mount();
    await scan("BBBB2222");
    await scan("[)>bag-right-after");
    expect(where()).toBe("/receive");
    expect(resolve.resolveScan).toHaveBeenCalledTimes(1);

    // Two steps: the router re-renders when an `act` ends, and the page
    // has to be up before the held scan is let go.
    await act(async () => {
      deliver(BOXES[0]);
      await new Promise(r => setTimeout(r, 20));
    });
    expect(where()).toBe("/storage/box-1/intake");
    await act(async () => {
      await new Promise(r => setTimeout(r, 400));
    });
    expect(queryClient.getQueryData(["ws", "ws-1", "storage", "box-1"])).toEqual(BOXES[0]);
    expect(intakeScans).toEqual(["[)>bag-right-after"]);
    expect(resolve.resolveScan).toHaveBeenCalledTimes(1);
  });

  it("stays, with the waiting bags, when the box cannot be loaded", async () => {
    serveBoxes(() => Promise.reject(new Error("gone")));
    mount();
    resolve.resolveScan.mockResolvedValueOnce(BAG);
    await scan("[)>label-a");
    resolve.resolveScan.mockResolvedValueOnce(BOX);
    await scan("BBBB2222");
    expect(where()).toBe("/receive");
    expect(heldLabels()).toHaveLength(1);
    expect(toast.error).toHaveBeenCalledWith("Could not look up that scan");
  });

  it("refuses an archived box", async () => {
    serveBoxes(() => Promise.resolve({ ...BOXES[0], archived_at: "2026-01-01T00:00:00Z" }));
    resolve.resolveScan.mockResolvedValue(BOX);
    mount();
    await scan("BBBB2222");
    expect(where()).toBe("/receive");
    expect(toast.error.mock.calls[0][0]).toContain("Box 3 is archived");
  });

  it("keeps the waiting list when the page is left and opened again, until a box takes it", async () => {
    resolve.resolveScan.mockResolvedValueOnce(BAG);
    const first = mount();
    await scan("[)>label-a");
    first.unmount();

    mount();
    expect(heldLabels()).toEqual(["LM358 — Lot AAA"]);
    resolve.resolveScan.mockResolvedValueOnce(BOX);
    await scan("BBBB2222");
    expect(state().heldScans).toHaveLength(1);
    expect(loadHeld()).toEqual([]);
  });

  it("reads a damaged stored list as empty", () => {
    sessionStorage.setItem("receive:held", "{not json");
    expect(loadHeld()).toEqual([]);
    saveHeld([{ kind: "label", raw: "[)>x", label: "LM358" }]);
    expect(loadHeld()).toHaveLength(1);
    saveHeld([]);
    expect(sessionStorage.getItem("receive:held")).toBeNull();
  });

  it("holds bags scanned before a box and hands them to that box", async () => {
    mount();
    resolve.resolveScan.mockResolvedValueOnce(BAG);
    await scan("[)>label-a");
    resolve.resolveScan.mockResolvedValueOnce(BLANK);
    await scan("https://parts.example.com/c/AB3Q7K2M");
    expect(where()).toBe("/receive");
    expect(heldLabels()).toEqual(["LM358 — Lot AAA", "Blank sticker AB3Q7K2M"]);
    expect(screen.getByText("2 bags waiting for a box")).toBeTruthy();

    resolve.resolveScan.mockResolvedValueOnce(BOX);
    await scan("BBBB2222");
    expect(where()).toBe("/storage/box-1/intake");
    expect(state()).toEqual({
      heldScans: [
        { kind: "label", raw: "[)>label-a", label: "LM358 — Lot AAA" },
        { kind: "sticker", code: "AB3Q7K2M", label: "Blank sticker AB3Q7K2M" },
      ],
    });
  });

  it("keeps a sticker that names a bag or a part as its code", async () => {
    mount();
    resolve.resolveScan.mockResolvedValueOnce({ ...BAG, kind: "object", code: "CCCC3333" });
    await scan("CCCC3333");
    resolve.resolveScan.mockResolvedValueOnce(BOX);
    await scan("BBBB2222");
    expect(state().heldScans).toEqual([{ kind: "sticker", code: "CCCC3333", label: "LM358 — Lot AAA" }]);
  });

  it("holds the same bag once", async () => {
    resolve.resolveScan.mockResolvedValue(BAG);
    mount();
    await scan("[)>label-a");
    await scan("[)>label-a");
    expect(heldLabels()).toHaveLength(1);
    expect(toast.info).toHaveBeenCalledWith("That bag is already waiting — now scan the box");
  });

  it("holds a distributor label of a part the library does not have yet", async () => {
    resolve.resolveScan.mockResolvedValue({ kind: "unknown", text: "NEW-PART-1", bag: { mpn: "NEW-PART-1" } });
    mount();
    await scan("[)>new");
    expect(heldLabels()).toEqual(["NEW-PART-1"]);
  });

  it("refuses text that is neither a box nor a known bag", async () => {
    resolve.resolveScan.mockResolvedValue({ kind: "unknown", text: "hello", bag: null });
    mount();
    await scan("hello");
    expect(where()).toBe("/receive");
    expect(heldLabels()).toEqual([]);
    expect(toast.error.mock.calls[0][0]).toContain("scan the box first");
    expect(sounds.playScanSound).toHaveBeenCalledWith("error");
  });

  it("refuses a label that names something else", async () => {
    resolve.resolveScan.mockResolvedValue({ ...BOX, entityType: "order", label: "PO-17" });
    mount();
    await scan("DDDD4444");
    expect(where()).toBe("/receive");
    expect(toast.error.mock.calls[0][0]).toBe("PO-17 is not a box or a bag");
  });

  it("lets a waiting bag be taken off the list", async () => {
    resolve.resolveScan.mockResolvedValue(BAG);
    mount();
    await scan("[)>label-a");
    fireEvent.click(screen.getByRole("button", { name: "Remove LM358 — Lot AAA" }));
    expect(heldLabels()).toEqual([]);
  });

  it("hands the waiting bags to a box chosen by hand", async () => {
    resolve.resolveScan.mockResolvedValue(BAG);
    mount();
    await scan("[)>label-a");
    fireEvent.change(screen.getByLabelText("Or choose the box"), { target: { value: "reel" } });
    expect(screen.queryByRole("link", { name: "Box 3" })).toBeNull();
    fireEvent.click(await screen.findByRole("link", { name: "Reel shelf" }));
    expect(where()).toBe("/storage/box-2/intake");
    expect(state().heldScans).toHaveLength(1);
  });

  it("reports a failed lookup and stays", async () => {
    resolve.resolveScan.mockRejectedValue(new Error("offline"));
    mount();
    await scan("BBBB2222");
    expect(where()).toBe("/receive");
    expect(toast.error).toHaveBeenCalledWith("Could not look up that scan");
  });
});
