/**
 * `/c/:code` on a pre-printed blank sticker: "Assign this sticker".
 *
 * Pinned: an unassigned code renders the assign view instead of "not
 * found"; a bag sticker's form posts box intake with the sticker `code`
 * (a picked part by id, an unknown MPN by `mpn`) and opens the new lot; a
 * board sticker opens "this is a new board": with a lot it labels one piece
 * of the lot (lot intake), without one it creates a unit by part, and both
 * open the new unit. Either view can switch to the other.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import CodeResolve from "../CodeResolve";

const getMock = vi.fn();
const postMock = vi.fn();

vi.mock("@/lib/queryKeys", () => ({
  useWsKey: (...rest: unknown[]) => ["ws", "test-ws", ...rest],
}));
vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn(), info: vi.fn() } }));
vi.mock("@/components/scanner/Scanner", () => ({ default: () => <div data-testid="camera" /> }));
vi.mock("@/lib/api", async importOriginal => {
  const actual = await importOriginal<typeof import("@/lib/api")>();
  return {
    ...actual,
    api: {
      ...actual.api,
      get: (...args: unknown[]) => getMock(...args),
      post: (...args: unknown[]) => postMock(...args),
    },
  };
});

const CODE = "AB3Q7K2M";
const BOX = { id: "box1", name: "Shelf A", description: null, single_part_only: false, existing_parts_only: false, is_full: false, archived_at: null };
const PART = { id: "p1", name: "LM358", mpn: "LM358DR" };

const LOT = { id: "lot-1", name: "JLC batch", serial_number: null, created_at: "2026-12-01T10:00:00+00:00" };

function serve(labelKind: string, parts: unknown[] = [PART], lots: unknown[] = [LOT]) {
  getMock.mockImplementation((path: string) => {
    if (path.startsWith("/codes/")) {
      return Promise.resolve({
        code: CODE,
        entity_type: null,
        entity_id: null,
        state: "unassigned",
        label_kind: labelKind,
        batch_id: "b1",
      });
    }
    if (path === "/storage") return Promise.resolve([BOX]);
    if (path.startsWith("/parts?")) return Promise.resolve(parts);
    if (path === "/parts/p1/lots") return Promise.resolve(lots);
    return Promise.reject(new Error(`unexpected GET ${path}`));
  });
}

function renderAt() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={[`/c/${CODE}`]}>
        <Routes>
          <Route path="/c/:code" element={<CodeResolve />} />
          <Route path="/lots/:id/info" element={<div>LOT PAGE</div>} />
          <Route path="/units/:id/overview" element={<div>UNIT PAGE</div>} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

async function fillQuantityAndBox() {
  fireEvent.change(screen.getByLabelText("Quantity in the bag"), { target: { value: "40" } });
  await waitFor(() => expect(screen.getByRole("option", { name: "Shelf A" })).toBeTruthy());
  fireEvent.change(screen.getByLabelText("Box"), { target: { value: "box1" } });
}

beforeEach(() => {
  localStorage.clear();
  getMock.mockReset();
  postMock.mockReset();
});
afterEach(cleanup);

describe("Assign this sticker", () => {
  it("binds a bag sticker to a new lot of a picked part, in the chosen box", async () => {
    serve("bag");
    postMock.mockResolvedValue({ status: "added", lot_id: "lot-9", part: { id: "p1", name: "LM358" } });
    renderAt();

    expect(await screen.findByText("Assign this sticker")).toBeTruthy();
    fireEvent.change(screen.getByLabelText("Part (MPN or name)"), { target: { value: "LM358" } });
    fireEvent.click(await screen.findByRole("button", { name: /LM358DR/ }, { timeout: 5000 }));
    expect(screen.getByTestId("sticker-part-picked").textContent).toContain("LM358");
    await fillQuantityAndBox();
    fireEvent.click(screen.getByRole("button", { name: "Assign sticker to this bag" }));

    expect(await screen.findByText("LOT PAGE")).toBeTruthy();
    expect(postMock).toHaveBeenCalledWith("/storage/box1/intake", { code: CODE, quantity: 40, part_id: "p1", expect_blank: true });
    expect(localStorage.getItem("assignSticker:box")).toBe("box1");
  });

  it("sends an MPN that is not in the library as mpn, for the provider to create", async () => {
    serve("bag", []);
    postMock.mockResolvedValue({ status: "added", lot_id: "lot-2", part: { id: "p2", name: "NE555" } });
    renderAt();

    await screen.findByText("Assign this sticker");
    fireEvent.change(screen.getByLabelText("Part (MPN or name)"), { target: { value: "NE555" } });
    expect(await screen.findByText(/Not in the library/)).toBeTruthy();
    await fillQuantityAndBox();
    fireEvent.click(screen.getByRole("button", { name: "Assign sticker to this bag" }));

    await screen.findByText("LOT PAGE");
    expect(postMock).toHaveBeenCalledWith("/storage/box1/intake", { code: CODE, quantity: 40, mpn: "NE555", expect_blank: true });
  });

  it("keeps the button disabled until part, quantity and box are given", async () => {
    serve("bag");
    renderAt();
    await screen.findByText("Assign this sticker");
    const submit = screen.getByRole("button", { name: "Assign sticker to this bag" }) as HTMLButtonElement;
    expect(submit.disabled).toBe(true);
    fireEvent.change(screen.getByLabelText("Part (MPN or name)"), { target: { value: "X1" } });
    expect(submit.disabled).toBe(true);
    await fillQuantityAndBox();
    expect(submit.disabled).toBe(false);
  });

  it("labels one piece of the picked lot from a board sticker", async () => {
    serve("board");
    postMock.mockResolvedValue({ created: [{ id: "unit-7" }], existing: [] });
    renderAt();

    await screen.findByText("Assign this sticker");
    expect(screen.queryByRole("button", { name: "Assign sticker to this bag" })).toBeNull();
    fireEvent.change(screen.getByLabelText("Part"), { target: { value: "LM358" } });
    fireEvent.click(await screen.findByRole("button", { name: /LM358DR/ }, { timeout: 5000 }));
    // The part's only lot is pre-selected.
    await waitFor(() => expect((screen.getByLabelText("From lot") as HTMLSelectElement).value).toBe("lot-1"));
    fireEvent.change(screen.getByLabelText("State"), { target: { value: "assembled" } });
    fireEvent.click(screen.getByRole("button", { name: "This is a new board" }));

    expect(await screen.findByText("UNIT PAGE")).toBeTruthy();
    expect(postMock).toHaveBeenCalledWith("/lots/lot-1/units", { codes: [CODE], kind: "board", state: "assembled" });
  });

  it("creates a unit by part when no lot is chosen", async () => {
    serve("board", [PART], []);
    postMock.mockResolvedValue({ id: "unit-8" });
    renderAt();

    await screen.findByText("Assign this sticker");
    fireEvent.change(screen.getByLabelText("Part"), { target: { value: "LM358" } });
    fireEvent.click(await screen.findByRole("button", { name: /LM358DR/ }, { timeout: 5000 }));
    fireEvent.change(screen.getByLabelText("Kind"), { target: { value: "device" } });
    fireEvent.click(screen.getByRole("button", { name: "This is a new board" }));

    expect(await screen.findByText("UNIT PAGE")).toBeTruthy();
    expect(postMock).toHaveBeenCalledWith("/units", {
      part_id: "p1", kind: "device", state: "received", code: CODE, idempotency_key: `sticker-${CODE}`,
    });
  });

  it("lets a board sticker take the bag flow instead", async () => {
    serve("board");
    renderAt();
    await screen.findByText("Assign this sticker");
    fireEvent.click(screen.getByRole("button", { name: "A bag of parts" }));
    expect(await screen.findByRole("button", { name: "Assign sticker to this bag" })).toBeTruthy();
    expect(postMock).not.toHaveBeenCalled();
  });
});
