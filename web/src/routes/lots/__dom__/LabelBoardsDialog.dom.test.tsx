import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";

vi.mock("@/instrument", () => ({}));
vi.mock("@/lib/auth", () => ({ useAuth: () => ({ workspaceId: "ws-1" }) }));
vi.mock("@/lib/queryKeys", () => ({
  useWsKey: (...a: unknown[]) => ["ws-1", ...a],
  wsKeyOf: (ws: string, ...a: unknown[]) => [ws, ...a],
}));
const wedge = vi.hoisted(() => ({ onScan: null as null | ((code: string) => void) }));
vi.mock("@/components/scanner/useKeyboardWedge", () => ({
  useKeyboardWedge: (cb: (code: string) => void) => {
    wedge.onScan = cb;
  },
}));
vi.mock("@/components/scanner/Scanner", () => ({ default: () => <div data-testid="camera" /> }));
vi.mock("sonner", () => ({ toast: { info: vi.fn(), error: vi.fn(), success: vi.fn() } }));
const sounds = vi.hoisted(() => ({ playScanSound: vi.fn(), primeScanAudio: () => () => {} }));
vi.mock("@/components/scanner/scanSounds", () => sounds);
const http = vi.hoisted(() => ({ get: vi.fn(), post: vi.fn() }));
vi.mock("@/lib/api", () => {
  class ApiError extends Error {
    status: number;
    body: unknown;
    userMessage: string;
    constructor(status: number, body: unknown, msg = "api error") {
      super(msg);
      this.status = status;
      this.body = body;
      this.userMessage = msg;
    }
  }
  return { api: { get: http.get, post: http.post }, ApiError };
});

import { ApiError } from "@/lib/api";
import LabelBoardsDialog from "../LabelBoardsDialog";

const LOT = "lot-1";

function mount(onClose = vi.fn()) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={qc}>
      <LabelBoardsDialog lotId={LOT} open onClose={onClose} />
    </QueryClientProvider>,
  );
  return onClose;
}

async function scan(code: string) {
  await act(async () => {
    wedge.onScan?.(code);
  });
}

beforeEach(() => {
  http.get.mockResolvedValue({
    lot_id: LOT,
    summary: { on_hand: 3, units_in_stock: 1, units_total: 1, available: 2 },
    units: [{ id: "u0", code: "AAAA0000", kind: "board", state: "received" }],
  });
  http.post.mockReset();
  sounds.playScanSound.mockReset();
});
afterEach(cleanup);

describe("LabelBoardsDialog", () => {
  it("counts scans against what the lot has left and refuses duplicates", async () => {
    mount();
    await waitFor(() => expect(screen.getByTestId("label-count").textContent).toContain("/ 2"));

    await scan("7k2m-9qx4");
    expect(screen.getByTestId("label-count").textContent).toContain("1");
    expect(sounds.playScanSound).toHaveBeenLastCalledWith("success");

    await scan("7K2M9QX4");
    expect(screen.getByRole("status").textContent).toContain("already scanned");
    expect(sounds.playScanSound).toHaveBeenLastCalledWith("error");

    await scan("AAAA-0000");
    expect(screen.getByRole("status").textContent).toContain("already a unit of this lot");

    await scan("UUUU");
    expect(screen.getByRole("status").textContent).toContain("Not a unit label");

    await scan("7K2M9QX5");
    await scan("7K2M9QX6");
    expect(screen.getByRole("status").textContent).toContain("All 2");
    expect(screen.getByRole("button", { name: "Finish (2)" })).toBeTruthy();
  });

  it("posts the codes on finish and closes", async () => {
    http.post.mockResolvedValue({ created: [{ id: "u1" }], existing: [], summary: {} });
    const onClose = mount();
    await waitFor(() => expect(screen.getByTestId("label-count").textContent).toContain("/ 2"));
    await scan("7K2M9QX4");
    fireEvent.change(screen.getByLabelText("HW revision"), { target: { value: "r2" } });
    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: "Finish (1)" }));
    });
    expect(http.post).toHaveBeenCalledWith(`/lots/${LOT}/units`, {
      codes: ["7K2M9QX4"],
      kind: "board",
      state: "received",
      hw_revision: "r2",
    });
    expect(onClose).toHaveBeenCalled();
  });

  it("marks codes the server says are taken and stays open", async () => {
    http.post.mockRejectedValue(
      new (ApiError as unknown as new (s: number, b: unknown) => Error)(409, {
        code: "unit.code_taken",
        taken: ["7K2M9QX4"],
      }),
    );
    const onClose = mount();
    await waitFor(() => expect(screen.getByTestId("label-count").textContent).toContain("/ 2"));
    await scan("7K2M9QX4");
    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: "Finish (1)" }));
    });
    expect(screen.getByRole("status").textContent).toContain("already used elsewhere");
    expect(screen.getByText("7K2M9QX4").className).toContain("text-danger");
    expect(onClose).not.toHaveBeenCalled();
  });
});
