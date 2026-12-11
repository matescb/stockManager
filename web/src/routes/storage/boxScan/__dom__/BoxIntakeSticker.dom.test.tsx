/**
 * Box intake with a pre-printed blank sticker as the bag's identity.
 *
 * Pinned: the sticker's QR URL (wedge or camera) and a bare code both reach
 * the sticker path; a blank sticker asks for the part, then the count, and
 * the save carries `code` (never a bag signature); a bare 8-character text
 * the server does not know is still read as an MPN; a sticker bound to a
 * bag finds that bag; a sticker naming something else is refused.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { apiGet, apiPost, FakeApiError } from "./mocks";

vi.mock("@/instrument", () => ({}));
vi.mock("@/lib/auth", () => ({ useAuth: () => ({ workspaceId: "ws-1" }) }));
vi.mock("@/lib/queryKeys", () => ({ useWsKey: (...a: unknown[]) => ["ws-1", ...a] }));
const wedge = vi.hoisted(() => ({ onScan: null as null | ((code: string) => void) }));
vi.mock("@/components/scanner/useKeyboardWedge", () => ({
  useKeyboardWedge: (cb: (code: string) => void) => {
    wedge.onScan = cb;
  },
}));
const camera = vi.hoisted(() => ({
  onScan: null as null | ((r: { data: string; symbology: string }) => void),
}));
vi.mock("@/components/scanner/Scanner", () => ({
  default: ({ onScan }: { onScan: (r: { data: string; symbology: string }) => void }) => {
    camera.onScan = onScan;
    return <div data-testid="camera" />;
  },
}));
vi.mock("sonner", () => ({ toast: { info: vi.fn(), error: vi.fn(), success: vi.fn() } }));
vi.mock("@/components/scanner/scanSounds", () => ({
  playScanSound: vi.fn(),
  playScanBeep: vi.fn(),
  isScanSoundMuted: () => false,
  setScanSoundMuted: vi.fn(),
  primeScanAudio: () => () => {},
}));
vi.mock("@/lib/api", async () => {
  const m = await import("./mocks");
  return { api: { get: m.apiGet, post: m.apiPost }, ApiError: m.FakeApiError };
});

import BoxIntake from "../BoxIntake";

const CODE = "AB3Q7K2M";
const URL = `https://parts.example.com/c/${CODE}`;
const part = { id: "p1", name: "LM358", mpn: "LM358", manufacturer: "TI", description: null };
const blankCode = { code: CODE, state: "unassigned", label_kind: "bag", entity_type: null, entity_id: null };

function mount() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={qc}>
      <MemoryRouter initialEntries={["/storage/box1/intake"]}>
        <Routes>
          <Route path="/storage/:storageId/intake" element={<BoxIntake />} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

function typeScan(raw: string) {
  fireEvent.change(screen.getByPlaceholderText("Paste or type a bag code"), { target: { value: raw } });
  fireEvent.click(screen.getByRole("button", { name: "Scan" }));
}

const intakeBodies = () => apiPost.mock.calls.filter(c => c[0] === "/storage/box1/intake").map(c => c[1]);
const resolveBodies = () => apiPost.mock.calls.filter(c => c[0] === "/storage/box1/scan/resolve").map(c => c[1]);

/** Resolver: by code -> `byCode`; by MPN -> existing part. */
function mockServer(byCode: Record<string, unknown>) {
  apiPost.mockImplementation((url: string, body: { code?: string }) => {
    if (url.endsWith("/scan/resolve")) {
      return Promise.resolve(
        body.code
          ? { part: null, bag: null, provider: null, ...byCode }
          : { status: "existing_part", part, bag: null, provider: null },
      );
    }
    return Promise.resolve({ status: "added", part, part_created: false, lot_id: "l1", quantity: 25, moved_from: [], code: CODE });
  });
}

beforeEach(() => {
  sessionStorage.clear();
  localStorage.clear();
  apiGet.mockReset();
  apiPost.mockReset();
});
afterEach(cleanup);

describe("BoxIntake with a blank sticker", () => {
  it("asks for the part and the count, then saves one bag bound to the sticker", async () => {
    apiGet.mockResolvedValue(blankCode);
    mockServer({ status: "blank_code", code: blankCode });
    mount();
    wedge.onScan!(URL);

    const prompt = await screen.findByTestId("follow-up-prompt");
    expect(prompt.textContent).toContain(`part number of what is in this bag (sticker ${CODE})`);
    expect(apiGet).toHaveBeenCalledWith(`/codes/${CODE}`);
    expect(resolveBodies()).toEqual([{ code: CODE }]);
    expect(screen.getByText(`Blank sticker ${CODE}`)).toBeTruthy();

    wedge.onScan!("LM358");
    await waitFor(() =>
      expect(screen.getByTestId("follow-up-prompt").textContent).toContain("Scan or type the quantity"),
    );
    fireEvent.change(screen.getByPlaceholderText("or type the quantity"), { target: { value: "25" } });
    fireEvent.click(screen.getByRole("button", { name: "Use" }));

    await waitFor(() => expect(intakeBodies()).toHaveLength(1));
    expect(intakeBodies()[0]).toEqual({ quantity: 25, on_existing: "move", part_id: "p1", code: CODE });
    expect(resolveBodies()[1]).toEqual({ mpn: "LM358" });
  });

  it("reads the sticker QR from the camera too", async () => {
    apiGet.mockResolvedValue(blankCode);
    mockServer({ status: "blank_code", code: blankCode });
    mount();
    camera.onScan!({ data: URL, symbology: "QR" });
    expect((await screen.findByTestId("follow-up-prompt")).textContent).toContain(`sticker ${CODE}`);
  });

  it("takes a typed bare code when the server knows it", async () => {
    apiGet.mockResolvedValue(blankCode);
    mockServer({ status: "blank_code", code: blankCode });
    mount();
    typeScan("ab3q-7k2m");
    await screen.findByTestId("follow-up-prompt");
    expect(apiGet).toHaveBeenCalledWith(`/codes/${CODE}`);
    expect(resolveBodies()).toEqual([{ code: CODE }]);
  });

  it("reads an unknown 8-character text as an MPN, not a sticker", async () => {
    apiGet.mockRejectedValue(new FakeApiError(404, "code not found"));
    mockServer({ status: "not_found" });
    mount();
    typeScan("LM358DR2");
    await waitFor(() => expect(resolveBodies()).toHaveLength(1));
    expect(resolveBodies()[0]).toMatchObject({ mpn: "LM358DR2" });
    expect(resolveBodies()[0].code).toBeUndefined();
  });

  it("finds the bag a sticker already names", async () => {
    apiGet.mockResolvedValue({ ...blankCode, state: "assigned", entity_type: "lot", entity_id: "l7" });
    mockServer({
      status: "bag_here",
      part,
      bag: { lot_id: "l7", lot_name: `Bag ${CODE}`, here: true, quantity_here: 40, locations: [] },
      code: { ...blankCode, state: "assigned", entity_type: "lot", entity_id: "l7" },
    });
    mount();
    wedge.onScan!(URL);
    expect(await screen.findByText("Already in this box")).toBeTruthy();
    expect(intakeBodies()).toEqual([]);
  });

  it("asks only for the count when a stickered bag is empty", async () => {
    const bound = { ...blankCode, state: "assigned", entity_type: "lot", entity_id: "l7" };
    apiGet.mockResolvedValue(bound);
    mockServer({ status: "existing_part", part, code: bound });
    mount();
    wedge.onScan!(URL);

    const prompt = await screen.findByTestId("follow-up-prompt");
    expect(prompt.textContent).toContain("Scan or type the quantity");
    expect(prompt.textContent).not.toContain("part number");
    fireEvent.change(screen.getByPlaceholderText("or type the quantity"), { target: { value: "12" } });
    fireEvent.click(screen.getByRole("button", { name: "Use" }));

    await waitFor(() => expect(intakeBodies()).toHaveLength(1));
    expect(intakeBodies()[0]).toEqual({ quantity: 12, on_existing: "move", part_id: "p1", code: CODE });
    expect(resolveBodies()).toEqual([{ code: CODE }]);
  });

  it("moves a stickered bag from another box with the count it has there", async () => {
    const bound = { ...blankCode, state: "assigned", entity_type: "lot", entity_id: "l7" };
    apiGet.mockResolvedValue(bound);
    mockServer({
      status: "bag_elsewhere",
      part,
      bag: {
        lot_id: "l7",
        lot_name: `Bag ${CODE}`,
        here: false,
        quantity_here: 0,
        locations: [{ storage_location_id: "boxA", name: "Box A", quantity: 40 }],
      },
      code: bound,
    });
    mount();
    wedge.onScan!(URL);

    const move = await screen.findByRole("button", { name: /Move here/ });
    expect((move as HTMLButtonElement).disabled).toBe(false);
    fireEvent.click(move);

    await waitFor(() => expect(intakeBodies()).toHaveLength(1));
    expect(intakeBodies()[0]).toEqual({ quantity: 40, on_existing: "move", part_id: "p1", code: CODE });
  });

  it("refuses a sticker that names something other than a bag", async () => {
    apiGet.mockResolvedValue({ ...blankCode, state: "assigned", entity_type: "order", entity_id: "o1" });
    mockServer({ status: "code_not_bag", code: { ...blankCode, entity_type: "order", entity_id: "o1" } });
    mount();
    wedge.onScan!(URL);
    expect(await screen.findByText(`Sticker ${CODE} is not a bag's: it names order`)).toBeTruthy();
    expect(intakeBodies()).toEqual([]);
  });

  it("does not add the same sticker twice", async () => {
    apiGet.mockResolvedValue(blankCode);
    mockServer({ status: "blank_code", code: blankCode });
    mount();
    wedge.onScan!(URL);
    await screen.findByTestId("follow-up-prompt");
    fireEvent.click(screen.getByRole("button", { name: /Cancel/ }));
    wedge.onScan!(URL);
    await waitFor(() => expect(apiGet).toHaveBeenCalledTimes(2));
    expect(screen.getAllByTestId("intake-row")).toHaveLength(1);
  });
});
