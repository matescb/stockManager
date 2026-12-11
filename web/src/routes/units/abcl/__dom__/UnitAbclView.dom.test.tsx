/**
 * ABCL page (ADR-0038) — DOM behaviour.
 *
 * * the live tree renders depth-first, one row per unit, indented by depth,
 *   with serial, firmware, identifiers and modifications;
 * * secrets show as a count only;
 * * the print stylesheet ships, and the controls / snapshot panel are no-print;
 * * "Take snapshot" posts the reason; "View" loads a frozen version;
 * * "Diff vs live" asks the server for the diff and renders it.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { render, cleanup, screen, waitFor, fireEvent } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import type { AbclItem } from "../types";

vi.mock("@/instrument", () => ({}));
vi.mock("@/lib/auth", () => ({ useAuth: () => ({ workspaceId: "ws-1" }) }));
vi.mock("@/lib/queryKeys", () => ({
  useWsKey: (...args: unknown[]) => ["ws-1", ...args],
  wsKeyOf: (...args: unknown[]) => args,
}));

const requested: string[] = [];
const posted: { url: string; body: unknown }[] = [];

function item(over: Partial<AbclItem> & { unit_id: string }): AbclItem {
  return {
    serial: null,
    parent_unit_id: null,
    depth: 0,
    kind: "board",
    part: { id: "p", name: "Part", mpn: null, manufacturer: null },
    hw_revision: null,
    state: "received",
    fw_version: null,
    fw_image_sha256: null,
    identifiers: [],
    modifications: [],
    installed_since: null,
    secrets_count: 0,
    ...over,
  };
}

const LIVE = {
  header: {
    unit_id: "dev",
    serial: "7K2M9QX4",
    kind: "device",
    part: { id: "pd", name: "Gateway", mpn: "GW-1", manufacturer: "ACME" },
    generated_at: "2026-12-11T10:00:00+00:00",
    generated_by: { user_id: "u1", name: "Owner" },
    item_count: 3,
  },
  items: [
    item({ unit_id: "dev", serial: "7K2M9QX4", kind: "device", part: { id: "pd", name: "Gateway", mpn: "GW-1", manufacturer: "ACME" } }),
    item({
      unit_id: "brd",
      parent_unit_id: "dev",
      depth: 1,
      serial: "BRD00001",
      part: { id: "pb", name: "Main board", mpn: "MB-2", manufacturer: "JLC" },
      hw_revision: "r2",
      fw_version: "1.2.0",
      fw_image_sha256: "a".repeat(64),
      identifiers: [{ kind: "mcu_uid", value: "UID-1" }],
      modifications: [
        {
          occurred_at: "2026-12-01T08:00:00+00:00",
          text: "R12 replaced with 4k7",
          by: { user_id: "u1", name: "Owner", token_id: null, station: null },
        },
      ],
      installed_since: "2026-12-02T08:00:00+00:00",
      secrets_count: 2,
    }),
    item({ unit_id: "sim", parent_unit_id: "brd", depth: 2, kind: "sim", serial: "SIM00001", part: { id: "ps", name: "IoT SIM", mpn: null, manufacturer: null }, identifiers: [{ kind: "iccid", value: "8988001" }] }),
  ],
};

const SNAPSHOTS = [
  { id: "s2", unit_id: "dev", version: 2, reason: "after repair", created_at: "2026-12-05T00:00:00+00:00", created_by: "u1", item_count: 3 },
  { id: "s1", unit_id: "dev", version: 1, reason: "shipped", created_at: "2026-12-03T00:00:00+00:00", created_by: "u1", item_count: 3 },
];

const SNAPSHOT_1 = {
  ...SNAPSHOTS[1],
  content: { ...LIVE, items: LIVE.items.map((i) => (i.unit_id === "brd" ? { ...i, fw_version: "1.0.0" } : i)) },
};

const DIFF = {
  from: { live: false, version: 1 },
  to: { live: true, version: null },
  added: [{ unit_id: "sim", serial: "SIM00001", kind: "sim", part_name: "IoT SIM", parent_unit_id: "brd", depth: 2 }],
  removed: [],
  changed: [{ unit_id: "brd", serial: "BRD00001", changes: { fw_version: { from: "1.0.0", to: "1.2.0" } } }],
  fw_changes: [
    { unit_id: "brd", serial: "BRD00001", from: { fw_version: "1.0.0", fw_image_sha256: null }, to: { fw_version: "1.2.0", fw_image_sha256: null } },
  ],
};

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
  return {
    ApiError,
    api: {
      get: vi.fn((url: string) => {
        requested.push(url);
        if (url.includes("/abcl/diff")) return Promise.resolve(DIFF);
        if (url.endsWith("/abcl/snapshots/1")) return Promise.resolve(SNAPSHOT_1);
        if (url.endsWith("/abcl/snapshots")) return Promise.resolve(SNAPSHOTS);
        if (url.endsWith("/abcl")) return Promise.resolve(LIVE);
        return Promise.resolve(null);
      }),
      post: vi.fn((url: string, body: unknown) => {
        posted.push({ url, body });
        return Promise.resolve({ ...SNAPSHOTS[0], version: 3, content: LIVE });
      }),
      patch: vi.fn(),
      delete: vi.fn(),
      upload: vi.fn(),
    },
  };
});

async function mount() {
  const { default: UnitAbclView } = await import("../UnitAbclView");
  const qc = new QueryClient({
    defaultOptions: { queries: { retry: false, gcTime: 0, staleTime: 0 }, mutations: { retry: false } },
  });
  return render(
    <QueryClientProvider client={qc}>
      <MemoryRouter initialEntries={["/units/dev/abcl"]}>
        <Routes>
          <Route path="/units/:unitId/abcl" element={<UnitAbclView />} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  vi.resetModules();
  requested.length = 0;
  posted.length = 0;
});

afterEach(() => cleanup());

describe("UnitAbclView", () => {
  it("renders the live tree depth-first with the as-built details", async () => {
    const { container } = await mount();
    await screen.findByText("Main board");
    const rows = [...container.querySelectorAll('[data-testid="abcl-row"]')];
    expect(rows.map((r) => r.getAttribute("data-depth"))).toEqual(["0", "1", "2"]);
    expect(rows[1].textContent).toContain("BRD00001");
    expect(rows[1].textContent).toContain("1.2.0");
    expect(rows[1].textContent).toContain("UID-1");
    expect(rows[1].textContent).toContain("R12 replaced with 4k7");
    expect(rows[2].textContent).toContain("8988001");
    // Secrets: a count, nothing else.
    const cells = rows[1].querySelectorAll("td");
    expect(cells[cells.length - 1].textContent).toBe("2");
    expect(requested).toContain("/units/dev/abcl");
  });

  it("ships a print stylesheet and keeps controls off the paper", async () => {
    const { container } = await mount();
    await screen.findByText("Main board");
    const style = container.querySelector("style");
    expect(style?.textContent).toContain("@media print");
    expect(style?.textContent).toContain("data-abcl-root");
    const csv = screen.getByText("CSV") as HTMLAnchorElement;
    expect(csv.getAttribute("href")).toBe("/api/units/dev/abcl?format=csv");
    expect(csv.closest(".abcl-noprint")).not.toBeNull();
    expect(screen.getByText("Snapshots").closest(".abcl-noprint")).not.toBeNull();
  });

  it("takes a snapshot with the typed reason", async () => {
    await mount();
    await screen.findByText("v2");
    fireEvent.change(screen.getByLabelText("Snapshot reason"), { target: { value: "shipped to ACME" } });
    fireEvent.click(screen.getByText("Take snapshot"));
    await waitFor(() => expect(posted).toHaveLength(1));
    expect(posted[0]).toEqual({ url: "/units/dev/abcl/snapshots", body: { reason: "shipped to ACME" } });
  });

  it("views a frozen snapshot and diffs it against live", async () => {
    const { container } = await mount();
    await screen.findByText("v1");
    fireEvent.click(screen.getAllByText("View")[1]);
    await screen.findByText(/Snapshot v1/);
    expect(container.textContent).toContain("1.0.0");
    expect(screen.getByText("CSV").getAttribute("href")).toBe("/api/units/dev/abcl/snapshots/1?format=csv");

    fireEvent.click(screen.getAllByText("Diff vs live")[1]);
    const diff = await screen.findByTestId("abcl-diff");
    expect(requested).toContain("/units/dev/abcl/diff?from=1&to=live");
    expect(diff.textContent).toContain("v1 → live");
    expect(diff.textContent).toContain("1.0.0 → 1.2.0");
    expect(diff.textContent).toContain("SIM00001");
  });

  it("offers a diff against the previous version", async () => {
    await mount();
    await screen.findByText("v2");
    fireEvent.click(screen.getByText("Diff vs v1"));
    await waitFor(() => expect(requested).toContain("/units/dev/abcl/diff?from=1&to=2"));
  });
});
