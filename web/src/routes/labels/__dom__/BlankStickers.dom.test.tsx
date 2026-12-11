/**
 * `/settings/blank-stickers` — print a batch, list batches, switch the roll.
 *
 * Pinned: "Print batch" mints with `print: true` for the chosen kind and
 * count; a batch held for another roll says "waiting for media"; the queue
 * shows held rows; switching the roll PUTs the media; batches list counts
 * and re-print; the sample-row button posts the sample sheet.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";

const getMock = vi.fn();
const postMock = vi.fn();
const putMock = vi.fn();
const toast = vi.hoisted(() => ({ success: vi.fn(), error: vi.fn(), warning: vi.fn(), info: vi.fn() }));

vi.mock("sonner", () => ({ toast }));
vi.mock("@/lib/auth", () => ({ useAuth: () => ({ workspaceId: "ws-1" }) }));
vi.mock("@/lib/queryKeys", () => ({
  useWsKey: (...rest: unknown[]) => ["ws", "ws-1", ...rest],
  wsKeyOf: (id: string, ...rest: unknown[]) => ["ws", id, ...rest],
}));
vi.mock("@/lib/api", async importOriginal => {
  const actual = await importOriginal<typeof import("@/lib/api")>();
  return {
    ...actual,
    api: {
      ...actual.api,
      get: (...a: unknown[]) => getMock(...a),
      post: (...a: unknown[]) => postMock(...a),
      put: (...a: unknown[]) => putMock(...a),
      parsed: {
        get: (p: string, schema: { parse: (v: unknown) => unknown }) => getMock(p).then((v: unknown) => schema.parse(v)),
        post: (p: string, schema: { parse: (v: unknown) => unknown }, body?: unknown) =>
          postMock(p, body).then((v: unknown) => schema.parse(v)),
      },
    },
  };
});

import BlankStickersPage from "../BlankStickers";

const BATCH = {
  batch_id: "b-1",
  label_kind: "bag",
  total: 12,
  assigned: 5,
  printed: 12,
  created_at: "2026-12-01T10:00:00Z",
  last_printed_at: "2026-12-01T10:00:00Z",
};
const QUEUE_HELD = { loaded: { width_mm: 25, height_mm: 25, columns: 1, key: "25x25x1" }, queue: [{ media: "10x5x6", queued: 3, held: true }] };

function serve(media: unknown = { loaded: null, queue: [] }, batches: unknown[] = [BATCH]) {
  getMock.mockImplementation((p: string) => {
    if (p === "/codes/blank/batches") return Promise.resolve(batches);
    if (p === "/printing/media") return Promise.resolve(media);
    return Promise.reject(new Error(`unexpected GET ${p}`));
  });
}

function mount() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={qc}>
      <MemoryRouter>
        <BlankStickersPage />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  getMock.mockReset();
  postMock.mockReset();
  putMock.mockReset();
  Object.values(toast).forEach(f => f.mockReset());
});
afterEach(cleanup);

describe("BlankStickersPage", () => {
  it("prints a board batch with print: true and shows the row count", async () => {
    serve();
    postMock.mockResolvedValue({
      batch_id: "b-2",
      label_kind: "board",
      codes: Array.from({ length: 12 }, (_, i) => ({ code: `C${i}` })),
      print: { rows: 2, jobs: [{ id: "j1", status: "queued", media: "10x5x6", error: null }] },
    });
    mount();
    fireEvent.click(screen.getByLabelText(/Board label, 10 x 5 mm/));
    fireEvent.change(screen.getByLabelText("How many"), { target: { value: "12" } });
    expect(screen.getByText(/2 printer rows/)).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: /Print batch/ }));

    await waitFor(() => expect(postMock).toHaveBeenCalled());
    expect(postMock).toHaveBeenCalledWith("/codes/blank", { count: 12, label_kind: "board", print: true });
    await waitFor(() => expect(toast.success).toHaveBeenCalled());
    expect(toast.success.mock.calls[0][0]).toContain("2 rows queued");
  });

  it("says a batch waits for the other roll", async () => {
    serve();
    postMock.mockResolvedValue({
      batch_id: "b-3",
      label_kind: "bag",
      codes: [{ code: "A" }],
      print: { rows: 1, jobs: [{ id: "j1", status: "queued", media: "25x25x1", error: "waiting for media 25x25x1" }] },
    });
    mount();
    fireEvent.change(screen.getByLabelText("How many"), { target: { value: "1" } });
    fireEvent.click(screen.getByRole("button", { name: /Print batch/ }));
    await waitFor(() => expect(toast.warning).toHaveBeenCalled());
    expect(toast.warning.mock.calls[0][0]).toContain("waiting for media 25x25x1");
  });

  it("refuses a count out of range", () => {
    serve();
    mount();
    fireEvent.change(screen.getByLabelText("How many"), { target: { value: "601" } });
    expect((screen.getByRole("button", { name: /Print batch/ }) as HTMLButtonElement).disabled).toBe(true);
  });

  it("shows held queue rows and switches the loaded roll", async () => {
    serve(QUEUE_HELD);
    putMock.mockResolvedValue({ loaded: { width_mm: 10, height_mm: 5, columns: 6, key: "10x5x6" }, queue: [] });
    mount();
    expect(await screen.findByText("waiting for media 10x5x6")).toBeTruthy();
    await waitFor(() => expect((screen.getByLabelText("Loaded roll") as HTMLSelectElement).value).toBe("25x25x1"));
    fireEvent.change(screen.getByLabelText("Loaded roll"), { target: { value: "10x5x6" } });
    await waitFor(() => expect(putMock).toHaveBeenCalled());
    expect(putMock).toHaveBeenCalledWith("/printing/media", { media: { width_mm: 10, height_mm: 5, columns: 6 } });
  });

  it("lists batches with assigned counts and re-prints only the unused stickers", async () => {
    serve();
    postMock.mockResolvedValue({ rows: 7, jobs: [] });
    mount();
    expect(await screen.findByTestId("sticker-batch")).toBeTruthy();
    expect(screen.getByText("5 / 12")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Re-print 7 unused" }));
    await waitFor(() =>
      expect(postMock).toHaveBeenCalledWith("/codes/blank/b-1/print", { only_unassigned: true }),
    );
  });

  it("queues the DataMatrix sample row", async () => {
    serve();
    postMock.mockResolvedValue({ rows: 1, jobs: [] });
    mount();
    fireEvent.click(screen.getByRole("button", { name: /DataMatrix sample row/ }));
    await waitFor(() => expect(postMock).toHaveBeenCalledWith("/printing/sample-sheet", {}));
  });
});
