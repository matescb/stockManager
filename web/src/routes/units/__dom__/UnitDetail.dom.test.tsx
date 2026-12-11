/**
 * Unit detail: the tab strip (incl. the Secrets and ABCL panels), Overview
 * (effective whereabouts through the parent chain, identifiers + add),
 * Contents (install by code, remove), History (newest first) and the
 * event dialogs. Every write must hit the convenience route that the
 * server turns into one record_event call.
 */
import { beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { preloadUnitChunks, apiGet, apiPost, detail, event, fakeBackend, renderRoutes, unit } from "./fixtures";
import { unitRoutes } from "../routes";

vi.mock("@/lib/api", async orig => (await import("./mocks")).apiModule(orig as never));
vi.mock("@/lib/queryKeys", async () => (await import("./mocks")).queryKeysModule());
vi.mock("@/lib/auth", async () => (await import("./mocks")).authModule());
vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));

// Rendered through lazy route chunks; the first render of a file can be
// slow on a loaded CI runner, so allow more than the 5 s default.
vi.setConfig({ testTimeout: 20_000 });
vi.mock("@/routes/labels/PrintLabelButton", () => ({ default: () => <button type="button">Print label</button> }));

const T = 10000;

beforeAll(preloadUnitChunks, 60_000);

/** Renders through the real route table, lazy chunks and all. */
function renderAt(path: string) {
  return renderRoutes(path, unitRoutes());
}

const lastPost = () => apiPost.mock.calls[apiPost.mock.calls.length - 1];

beforeEach(() => {
  cleanup();
  apiGet.mockReset();
  apiPost.mockReset();
  apiPost.mockResolvedValue({ event: event(9, "note", {}), replayed: false });
  fakeBackend({ "/units/u-1": detail() });
});

describe("UnitDetail tabs", () => {
  it("renders the strip with Secrets and ABCL tabs", async () => {
    renderAt("/units/u-1");
    await screen.findByRole("heading", { name: "Status" }, { timeout: T });
    for (const label of ["Overview", "Contents", "History", "Secrets", "ABCL"]) {
      expect(screen.getByRole("link", { name: label })).toBeDefined();
    }
  });

  it("mounts the secrets panel on the Secrets tab, metadata only", async () => {
    fakeBackend({ "/units/u-1": detail(), "/units/u-1/secrets": [], "/secret-recipients": [] });
    renderAt("/units/u-1/secrets");
    await screen.findByText("No secrets stored for this unit.", {}, { timeout: T });
    const urls = apiGet.mock.calls.map(c => String(c[0]));
    expect(urls.some(u => u.includes("/ciphertext"))).toBe(false);
  });

  it("mounts the ABCL view on the ABCL tab", async () => {
    const header = {
      unit_id: "u-1", serial: "GW000001", kind: "device",
      part: { id: "part-1", name: "Gateway v2", mpn: "GW-2", manufacturer: null },
      generated_at: "2026-12-11T10:00:00+00:00", generated_by: { user_id: null, name: null }, item_count: 1,
    };
    fakeBackend({
      "/units/u-1": detail(),
      "/units/u-1/abcl": { header, items: [] },
      "/units/u-1/abcl/snapshots": [],
    });
    renderAt("/units/u-1/abcl");
    await waitFor(() => expect(apiGet.mock.calls.some(c => String(c[0]) === "/units/u-1/abcl")).toBe(true), { timeout: T });
  });
});

describe("Overview", () => {
  it("names the effective whereabouts reached through the parent chain", async () => {
    fakeBackend({
      "/units/u-2": detail({
        ...unit({ id: "u-2", code: "MODEM001", place_id: null, parent_unit_id: "u-1", state: "installed" }),
        identifiers: [],
        effective_whereabouts: { storage_location_id: null, place_id: "pl-2", via_parent_unit_ids: ["u-1"] },
      }),
      "/units/u-1": detail(),
    });
    renderAt("/units/u-2/overview");
    const where = await screen.findByTestId("effective-whereabouts", {}, { timeout: T });
    await waitFor(() => expect(within(where).getByText("Pump station 3")).toBeDefined());
    expect(within(where).getByText("parent unit")).toBeDefined();
    // The "Inside" row names the parent by its code.
    await waitFor(() => expect(screen.getAllByText("7K2M9QX4").length).toBeGreaterThan(0));
  });

  it("lists identifiers and adds one through /identifiers", async () => {
    renderAt("/units/u-1/overview");
    await screen.findByText("356789012345678", {}, { timeout: T });
    fireEvent.change(screen.getByLabelText("Kind"), { target: { value: "iccid" } });
    fireEvent.change(screen.getByLabelText("Value"), { target: { value: "8942" } });
    fireEvent.click(screen.getByRole("button", { name: "Add" }));
    await waitFor(() => expect(apiPost).toHaveBeenCalled());
    const [path, body] = lastPost();
    expect(path).toBe("/units/u-1/identifiers");
    expect(body).toMatchObject({ kind: "iccid", value: "8942" });
    expect(String(body.idempotency_key)).toMatch(/^web-/);
  });

  it("changes state through /state", async () => {
    renderAt("/units/u-1/overview");
    fireEvent.click(await screen.findByRole("button", { name: "Change state" }, { timeout: T }));
    const dialog = await screen.findByRole("dialog");
    fireEvent.change(within(dialog).getByLabelText("New state"), { target: { value: "returned" } });
    fireEvent.change(within(dialog).getByLabelText("Comment"), { target: { value: "RMA 12" } });
    fireEvent.click(within(dialog).getByRole("button", { name: "Change state" }));
    await waitFor(() => expect(apiPost).toHaveBeenCalled());
    expect(lastPost()[0]).toBe("/units/u-1/state");
    expect(lastPost()[1]).toMatchObject({ state: "returned", comment: "RMA 12" });
  });

  it("moves to a place through /move", async () => {
    renderAt("/units/u-1/overview");
    fireEvent.click(await screen.findByRole("button", { name: "Move" }, { timeout: T }));
    const dialog = await screen.findByRole("dialog");
    await within(dialog).findByRole("option", { name: "Pump station 3 (site)" });
    fireEvent.change(within(dialog).getByLabelText("Destination"), { target: { value: "place:pl-2" } });
    fireEvent.click(within(dialog).getByRole("button", { name: "Move" }));
    await waitFor(() => expect(apiPost).toHaveBeenCalled());
    expect(lastPost()[0]).toBe("/units/u-1/move");
    expect(lastPost()[1]).toMatchObject({ place_id: "pl-2" });
    expect(lastPost()[1]).not.toHaveProperty("storage_location_id");
  });
});

describe("Contents", () => {
  it("lists children and removes one back to stock", async () => {
    const child = unit({ id: "u-2", code: "MODEM001", part_id: "part-2", kind: "module", parent_unit_id: "u-1", place_id: null });
    fakeBackend({ "/units/u-1": detail({ children: [child] }) });
    renderAt("/units/u-1/contents");
    await screen.findByText("MODEM001", {}, { timeout: T });
    await screen.findByText("LTE modem");
    fireEvent.click(screen.getByRole("button", { name: "Remove" }));
    const dialog = await screen.findByRole("dialog");
    fireEvent.click(within(dialog).getByRole("button", { name: "Remove" }));
    await waitFor(() => expect(apiPost).toHaveBeenCalled());
    expect(lastPost()[0]).toBe("/units/u-1/remove");
    expect(lastPost()[1]).toMatchObject({ child_unit_id: "u-2" });
    expect(lastPost()[1]).not.toHaveProperty("place_id");
  });

  it("installs a child resolved by its code", async () => {
    fakeBackend({
      "/units/u-1": detail(),
      "/units/by-code/SIM00042": detail({ ...unit({ id: "u-9", code: "SIM00042", kind: "sim" }) }),
    });
    renderAt("/units/u-1/contents");
    const input = await screen.findByLabelText("Install by code", {}, { timeout: T });
    fireEvent.change(input, { target: { value: "SIM00042" } });
    fireEvent.click(screen.getByRole("button", { name: "Install" }));
    await waitFor(() => expect(apiPost).toHaveBeenCalled());
    expect(lastPost()[0]).toBe("/units/u-1/install");
    expect(lastPost()[1]).toMatchObject({ child_unit_id: "u-9" });
  });

  it("refuses to install a unit into itself without calling the server", async () => {
    fakeBackend({ "/units/u-1": detail(), "/units/by-code/7K2M9QX4": detail() });
    renderAt("/units/u-1/contents");
    const input = await screen.findByLabelText("Install by code", {}, { timeout: T });
    fireEvent.change(input, { target: { value: "7K2M9QX4" } });
    fireEvent.click(screen.getByRole("button", { name: "Install" }));
    await waitFor(() => expect(apiGet).toHaveBeenCalledWith("/units/by-code/7K2M9QX4"));
    expect(apiPost).not.toHaveBeenCalled();
  });
});

describe("History", () => {
  beforeEach(() => {
    fakeBackend({
      "/units/u-1": detail(),
      "/units/u-1/events": [
        event(1, "created", { state: "received" }),
        event(2, "fw_flashed", { fw_version: "1.4.2" }),
        event(3, "moved", { place_id: "pl-1", comment: "shipped" }),
      ],
    });
  });

  it("lists events newest first with readable summaries", async () => {
    renderAt("/units/u-1/history");
    await screen.findByText("to Acme Water", {}, { timeout: T });
    const rows = screen.getAllByTestId("unit-event");
    expect(rows.map(r => within(r).getAllByText(/./)[1].textContent)).toEqual([
      "Moved",
      "Firmware flashed",
      "Created",
    ]);
    expect(screen.getByText("shipped")).toBeDefined();
  });

  it("adds a modification as a modification event", async () => {
    renderAt("/units/u-1/history");
    fireEvent.click(await screen.findByRole("button", { name: "Record modification" }, { timeout: T }));
    const dialog = await screen.findByRole("dialog");
    fireEvent.change(within(dialog).getByLabelText("What was changed"), { target: { value: "R12 → 10k" } });
    fireEvent.click(within(dialog).getByRole("button", { name: "Record modification" }));
    await waitFor(() => expect(apiPost).toHaveBeenCalled());
    expect(lastPost()[0]).toBe("/units/u-1/events");
    expect(lastPost()[1]).toMatchObject({ kind: "modification", payload: { text: "R12 → 10k" } });
  });

  it("adds a note as a note event", async () => {
    renderAt("/units/u-1/history");
    fireEvent.click(await screen.findByRole("button", { name: "Add note" }, { timeout: T }));
    const dialog = await screen.findByRole("dialog");
    fireEvent.change(within(dialog).getByLabelText("Note"), { target: { value: "customer called" } });
    fireEvent.click(within(dialog).getByRole("button", { name: "Add note" }));
    await waitFor(() => expect(apiPost).toHaveBeenCalled());
    expect(lastPost()[1]).toMatchObject({ kind: "note", payload: { text: "customer called" } });
  });
});
