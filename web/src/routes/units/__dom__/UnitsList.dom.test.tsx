/**
 * Units list: columns (serial, part, state, whereabouts, parent), the
 * server-side filters, and open-by-code.
 */
import { beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, screen, waitFor } from "@testing-library/react";
import { apiGet, fakeBackend, renderRoutes, Route, unit } from "./fixtures";
import UnitsList from "../UnitsList";

vi.mock("@/lib/api", async orig => (await import("./mocks")).apiModule(orig as never));
vi.mock("@/lib/queryKeys", async () => (await import("./mocks")).queryKeysModule());
vi.mock("@/lib/auth", async () => (await import("./mocks")).authModule());
vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));

// Rendered through lazy route chunks; the first render of a file can be
// slow on a loaded CI runner, so allow more than the 5 s default.
vi.setConfig({ testTimeout: 20_000 });

const DEVICE = unit();
const MODEM = unit({
  id: "u-2",
  code: "MODEM001",
  part_id: "part-2",
  kind: "module",
  state: "installed",
  place_id: null,
  parent_unit_id: "u-1",
  fw_version: null,
});

function renderList(at = "/units") {
  return renderRoutes(
    at,
    <>
      <Route path="/units" element={<UnitsList />} />
      <Route path="/units/:id/overview" element={<div>UNIT PAGE</div>} />
    </>,
  );
}

function listCalls(): URLSearchParams[] {
  return apiGet.mock.calls
    .map(c => c[0] as string)
    .filter(p => p.startsWith("/units?"))
    .map(p => new URLSearchParams(p.split("?")[1]));
}

beforeEach(() => {
  cleanup();
  apiGet.mockReset();
  fakeBackend({ "/units": [DEVICE, MODEM] });
});

describe("UnitsList", () => {
  it("shows serial, part name, state, whereabouts and parent device", async () => {
    renderList();
    await screen.findByRole("cell", { name: "Gateway v2" }, { timeout: 10000 });
    expect(screen.getAllByText("7K2M9QX4").length).toBeGreaterThan(0);
    expect(screen.getByRole("cell", { name: "LTE modem" })).toBeDefined();
    expect(screen.getAllByText("deployed").some(el => el.className.includes("pill"))).toBe(true);
    // Device sits at a place; the modem is inside the device.
    expect(screen.getByRole("cell", { name: "Acme Water" })).toBeDefined();
    expect(screen.getByRole("cell", { name: "in 7K2M9QX4" })).toBeDefined();
  });

  it("sends the state filter to the server and keeps it in the URL", async () => {
    renderList();
    await screen.findByRole("cell", { name: "Gateway v2" }, { timeout: 10000 });
    fireEvent.change(screen.getByRole("combobox", { name: "State" }), { target: { value: "repair" } });
    await waitFor(() => expect(listCalls().some(q => q.get("state") === "repair")).toBe(true));
  });

  it("reads filters from the URL (Places link to units at a place)", async () => {
    renderList("/units?place_id=pl-1");
    await screen.findByRole("cell", { name: "Gateway v2" }, { timeout: 10000 });
    expect(listCalls()[0].get("place_id")).toBe("pl-1");
  });

  it("searches identifiers server-side", async () => {
    renderList();
    await screen.findByRole("cell", { name: "Gateway v2" }, { timeout: 10000 });
    const box = screen.getByLabelText("Code or identifier");
    fireEvent.change(box, { target: { value: "356789" } });
    fireEvent.submit(box.closest("form")!);
    await waitFor(() => expect(listCalls().some(q => q.get("q") === "356789")).toBe(true));
  });

  it("opens a unit by its scanned label URL", async () => {
    fakeBackend({ "/units": [DEVICE], "/units/by-code/7K2M9QX4": { ...DEVICE } });
    renderList();
    await screen.findByRole("cell", { name: "Gateway v2" }, { timeout: 10000 });
    fireEvent.change(screen.getByLabelText("Unit code"), {
      target: { value: "https://parts.example.com/c/7K2M9QX4" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Open" }));
    await screen.findByText("UNIT PAGE");
  });
});
