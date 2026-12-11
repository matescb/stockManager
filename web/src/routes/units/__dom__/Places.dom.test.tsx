/** Places: the tree, create (as a sub-place), and the units-here list. */
import { beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { preloadUnitChunks, apiGet, apiPost, fakeBackend, PLACES, renderRoutes, unit } from "./fixtures";
import { unitRoutes } from "../routes";

vi.mock("@/lib/api", async orig => (await import("./mocks")).apiModule(orig as never));
vi.mock("@/lib/queryKeys", async () => (await import("./mocks")).queryKeysModule());
vi.mock("@/lib/auth", async () => (await import("./mocks")).authModule());
vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));

// Rendered through lazy route chunks; the first render of a file can be
// slow on a loaded CI runner, so allow more than the 5 s default.
vi.setConfig({ testTimeout: 20_000 });

const T = 10000;

beforeAll(preloadUnitChunks, 60_000);

function renderAt(path: string) {
  return renderRoutes(path, unitRoutes());
}

beforeEach(() => {
  cleanup();
  apiGet.mockReset();
  apiPost.mockReset();
  fakeBackend({
    "/places/pl-1": PLACES[0],
    "/units": [unit()],
  });
});

describe("Places", () => {
  it("renders customers with their sites nested below", async () => {
    renderAt("/places");
    const list = await screen.findByRole("list", { name: "Places" }, { timeout: T });
    const items = within(list).getAllByRole("listitem");
    expect(items.map(li => within(li).getByRole("link", { name: /Acme|Pump/ }).textContent)).toEqual([
      "Acme Water",
      "Pump station 3",
    ]);
    expect(items[1].getAttribute("style")).toContain("2rem");
  });

  it("creates a place through POST /places", async () => {
    apiPost.mockResolvedValue({ ...PLACES[0], id: "pl-9", name: "Repair Co" });
    renderAt("/places");
    await screen.findByRole("list", { name: "Places" }, { timeout: T });
    fireEvent.click(screen.getByRole("button", { name: "+ Place" }));
    const dialog = await screen.findByRole("dialog");
    fireEvent.change(within(dialog).getByLabelText("Name *"), { target: { value: "Repair Co" } });
    fireEvent.change(within(dialog).getByLabelText("Kind"), { target: { value: "repair" } });
    fireEvent.click(within(dialog).getByRole("button", { name: "Create" }));
    await waitFor(() => expect(apiPost).toHaveBeenCalled());
    expect(apiPost.mock.calls[0][0]).toBe("/places");
    expect(apiPost.mock.calls[0][1]).toMatchObject({ name: "Repair Co", kind: "repair", parent_place_id: null });
  });

  it("shows the units at a place, fetched with place_id", async () => {
    renderAt("/places/pl-1");
    await screen.findByRole("heading", { name: "Units here" }, { timeout: T });
    await screen.findByText("7K2M9QX4");
    const call = apiGet.mock.calls.map(c => c[0] as string).find(p => p.startsWith("/units?"));
    expect(new URLSearchParams(call!.split("?")[1]).get("place_id")).toBe("pl-1");
    expect(screen.getByRole("link", { name: "Pump station 3" })).toBeDefined();
  });
});
