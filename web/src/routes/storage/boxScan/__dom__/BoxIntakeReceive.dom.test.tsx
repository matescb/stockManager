/**
 * Box intake fed from the Receive page, and a blank sticker put on the bag
 * saved just before it.
 *
 * Pinned: bags handed over in the router state are each added as their own
 * bag, once, and the state is dropped so a reload does not add them again;
 * binding a sticker calls the assign endpoint for that bag's lot, never the
 * intake endpoint, and a bag that already has a sticker is reported.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { StrictMode } from "react";
import { MemoryRouter, Route, Routes, useLocation } from "react-router-dom";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { apiGet, apiPost, FakeApiError, RAW_A, RAW_B } from "./mocks";

vi.mock("@/instrument", () => ({}));
vi.mock("@/lib/auth", () => ({ useAuth: () => ({ workspaceId: "ws-1" }) }));
vi.mock("@/lib/queryKeys", () => ({ useWsKey: (...a: unknown[]) => ["ws-1", ...a] }));
const wedge = vi.hoisted(() => ({ onScan: null as null | ((code: string) => unknown) }));
vi.mock("@/components/scanner/useKeyboardWedge", () => ({
  useKeyboardWedge: (cb: (code: string) => unknown) => {
    wedge.onScan = cb;
  },
}));
vi.mock("@/components/scanner/Scanner", () => ({ default: () => <div data-testid="camera" /> }));
const toast = vi.hoisted(() => ({ info: vi.fn(), error: vi.fn(), success: vi.fn() }));
vi.mock("sonner", () => ({ toast }));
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
const part = { id: "p1", name: "LM358", mpn: "LM358", manufacturer: "TI", description: null };
const blankCode = { code: CODE, state: "unassigned", label_kind: "bag", entity_type: null, entity_id: null };

function State() {
  return <div data-testid="state">{JSON.stringify(useLocation().state)}</div>;
}

function mount(state?: unknown, strict = false) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const tree = (
    <QueryClientProvider client={qc}>
      <MemoryRouter initialEntries={[{ pathname: "/storage/box1/intake", state }]}>
        <State />
        <Routes>
          <Route path="/storage/:storageId/intake" element={<BoxIntake />} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>
  );
  return render(strict ? <StrictMode>{tree}</StrictMode> : tree);
}

const posts = (url: string) => apiPost.mock.calls.filter(c => c[0] === url).map(c => c[1]);
const rows = () => screen.queryAllByTestId("intake-row");

/** Resolver: a code is a blank sticker, anything else an existing part;
 *  each save is its own lot. */
function mockServer(assign: () => Promise<unknown> = () => Promise.resolve({})) {
  let lots = 0;
  apiPost.mockImplementation((url: string, body: { code?: string; quantity?: number }) => {
    if (url.endsWith("/assign")) return assign();
    if (url.endsWith("/scan/resolve")) {
      return Promise.resolve(
        body.code
          ? { status: "blank_code", part: null, bag: null, provider: null, code: blankCode }
          : { status: "existing_part", part, bag: null, provider: null },
      );
    }
    lots += 1;
    return Promise.resolve({ status: "added", part, part_created: false, lot_id: `l${lots}`, quantity: body.quantity, moved_from: [] });
  });
}

beforeEach(() => {
  sessionStorage.clear();
  localStorage.clear();
  apiGet.mockReset();
  apiPost.mockReset();
  vi.clearAllMocks();
});
afterEach(cleanup);

describe("BoxIntake opened from the Receive page", () => {
  it("adds every bag that was waiting, each as its own bag, and forgets the hand-over", async () => {
    mockServer();
    mount({
      heldScans: [
        { kind: "label", raw: RAW_A, label: "LM358" },
        { kind: "label", raw: RAW_B, label: "LM358" },
        { kind: "sticker", code: CODE, label: `Blank sticker ${CODE}` },
      ],
    });

    await waitFor(() => expect(rows()).toHaveLength(3));
    await waitFor(() => expect(posts("/storage/box1/intake")).toHaveLength(2));
    expect(posts("/storage/box1/intake").map(b => b.quantity).sort()).toEqual([100, 50]);
    expect(screen.getByText(`Blank sticker ${CODE}`)).toBeTruthy();
    expect(posts("/storage/box1/scan/resolve")).toContainEqual({ code: CODE });
    await waitFor(() => expect(screen.getByTestId("state").textContent).toBe("null"));
  });

  it("adds a waiting plain part number as a bag, not as the answer to another bag's question", async () => {
    mockServer();
    // RAW_A's twin without a quantity raises "how many?"; the part number
    // that follows must still become its own row.
    const noQty = RAW_A.replace("\x1dQ100", "");
    mount({
      heldScans: [
        { kind: "label", raw: noQty, label: "LM358" },
        { kind: "label", raw: "NE555", label: "NE555" },
      ],
    });
    await waitFor(() => expect(rows()).toHaveLength(2));
    expect(toast.error).not.toHaveBeenCalled();
  });

  it("adds them once when effects run twice (StrictMode)", async () => {
    mockServer();
    mount({ heldScans: [{ kind: "label", raw: RAW_A, label: "LM358" }] }, true);
    await waitFor(() => expect(posts("/storage/box1/intake")).toHaveLength(1));
    await new Promise(r => setTimeout(r, 50));
    expect(rows()).toHaveLength(1);
    expect(posts("/storage/box1/intake")).toHaveLength(1);
  });

  it("offers a waiting sticker for the bag that was waiting just before it", async () => {
    mockServer();
    apiGet.mockResolvedValue(blankCode);
    mount({
      heldScans: [
        { kind: "label", raw: RAW_A, label: "LM358" },
        { kind: "sticker", code: CODE, label: `Blank sticker ${CODE}` },
      ],
    });
    expect(await screen.findByRole("button", { name: BIND_A })).toBeTruthy();
  });

  it("does nothing without a hand-over", async () => {
    mockServer();
    mount({ queuedScan: "x" });
    await new Promise(r => setTimeout(r, 20));
    expect(rows()).toHaveLength(0);
    expect(apiPost).not.toHaveBeenCalled();
  });
});

const BIND_A = "Put this sticker on the last bag (LM358 · Lot AAA · qty 100)";
const STICKER_URL = `https://parts.example.com/c/${CODE}`;

describe("a blank sticker scanned after a saved bag", () => {
  async function bagThenSticker() {
    apiGet.mockResolvedValue(blankCode);
    mount();
    await wedge.onScan!(RAW_A);
    await screen.findByText("Added");
    await wedge.onScan!(`https://parts.example.com/c/${CODE}`);
    return screen.findByRole("button", { name: BIND_A });
  }

  it("can be put on that bag: the code is assigned to the bag's lot", async () => {
    mockServer();
    fireEvent.click(await bagThenSticker());

    await waitFor(() => expect(rows()).toHaveLength(1));
    expect(posts(`/codes/${CODE}/assign`)).toEqual([{ entity_type: "lot", entity_id: "l1" }]);
    expect(rows()[0].textContent).toContain(`sticker ${CODE}`);
    expect(posts("/storage/box1/intake")).toHaveLength(1);
    expect(posts("/storage/box1/intake")[0].code).toBeUndefined();
    expect(screen.queryByTestId("follow-up-prompt")).toBeNull();
    expect(toast.success).toHaveBeenCalledWith(`Sticker ${CODE} now names this bag`);

    // The same sticker again points at the bag instead of starting a new one.
    await wedge.onScan!(`https://parts.example.com/c/${CODE}`);
    expect(toast.info).toHaveBeenCalledWith("Sticker already scanned — edit its count below");
    expect(rows()).toHaveLength(1);
  });

  it("says so when the bag already carries a sticker, and keeps the row", async () => {
    const taken = Object.assign(new FakeApiError(409, "this object already has a code"), {
      body: { existing_code: "ZZZZ9999" },
    });
    mockServer(() => Promise.reject(taken));
    fireEvent.click(await bagThenSticker());

    await waitFor(() => expect(toast.error).toHaveBeenCalledWith("That bag already carries sticker ZZZZ9999"));
    expect(rows()).toHaveLength(2);
    expect(screen.getByText(`Blank sticker ${CODE}`)).toBeTruthy();
  });

  it("reads a bag scanned while the sticker is being bound as a new bag, not as the sticker's part", async () => {
    let finish: (v: unknown) => void = () => {};
    mockServer(() => new Promise(done => { finish = done; }));
    fireEvent.click(await bagThenSticker());
    await waitFor(() => expect(screen.queryByTestId("follow-up-prompt")).toBeNull());

    await wedge.onScan!("NE555");
    await waitFor(() => expect(rows()).toHaveLength(3));
    finish({});
    await waitFor(() => expect(rows()).toHaveLength(2));
    // The sticker row is gone; the bag scanned meanwhile kept its own row.
    expect(screen.queryByText(`Blank sticker ${CODE}`)).toBeNull();
    expect(posts("/storage/box1/scan/resolve")).toContainEqual(expect.objectContaining({ mpn: "NE555" }));
    expect(posts("/storage/box1/intake").every(b => b.code === undefined)).toBe(true);
  });

  it("asks for the sticker's part again when the binding fails", async () => {
    mockServer(() => Promise.reject(new FakeApiError(500, "Server error")));
    fireEvent.click(await bagThenSticker());
    await waitFor(() => expect(toast.error).toHaveBeenCalledWith("Server error"));
    expect((await screen.findByTestId("follow-up-prompt")).textContent).toContain(`sticker ${CODE}`);
  });

  it("offers the bag that was scanned again, not the one added last", async () => {
    mockServer();
    apiGet.mockResolvedValue(blankCode);
    mount();
    await wedge.onScan!(RAW_A);
    await wedge.onScan!(RAW_B);
    await waitFor(() => expect(screen.getAllByText("Added")).toHaveLength(2));
    await wedge.onScan!(RAW_A);
    await wedge.onScan!(STICKER_URL);
    expect(await screen.findByRole("button", { name: BIND_A })).toBeTruthy();
  });

  it("withdraws the offer when that bag is removed from the list", async () => {
    mockServer();
    apiGet.mockResolvedValue(blankCode);
    mount();
    await wedge.onScan!(RAW_B);
    await screen.findByText("Added");
    await wedge.onScan!(RAW_A);
    await waitFor(() => expect(screen.getAllByText("Added")).toHaveLength(2));
    await wedge.onScan!(STICKER_URL);
    await screen.findByRole("button", { name: BIND_A });
    // Rows are newest first: sticker, bag A, bag B.
    fireEvent.click(screen.getAllByRole("button", { name: "Remove from list" })[1]);
    await waitFor(() => expect(rows()).toHaveLength(2));
    expect(screen.queryByRole("button", { name: /Put this sticker on the last bag/ })).toBeNull();
  });

  it("is not offered when the sticker is the first thing scanned", async () => {
    mockServer();
    apiGet.mockResolvedValue(blankCode);
    mount();
    await wedge.onScan!(`https://parts.example.com/c/${CODE}`);
    await screen.findByTestId("follow-up-prompt");
    expect(screen.queryByRole("button", { name: /Put this sticker on the last bag/ })).toBeNull();
  });
});
