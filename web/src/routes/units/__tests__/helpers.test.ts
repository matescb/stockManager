import { describe, expect, it } from "vitest";
import { descendantIds, flattenPlaces } from "../placeTree";
import { codeFromScan } from "../scan";
import { unitListQuery, type Place, type UnitEvent } from "../types";
import { eventSummary } from "../UnitHistory";

const place = (id: string, name: string, parent: string | null = null): Place => ({
  id,
  name,
  kind: parent ? "site" : "customer",
  parent_place_id: parent,
  note: null,
  archived_at: null,
});

describe("codeFromScan", () => {
  it("extracts the code from a scanned label URL", () => {
    expect(codeFromScan("https://parts.example.com/c/7K2M9QX4")).toBe("7K2M9QX4");
    expect(codeFromScan("https://parts.example.com/c/7K2M9QX4?x=1")).toBe("7K2M9QX4");
  });
  it("passes a bare code through, trimmed", () => {
    expect(codeFromScan("  7k2m-9qx4 ")).toBe("7k2m-9qx4");
  });
});

describe("unitListQuery", () => {
  it("drops empty filters and always sends a limit", () => {
    const q = new URLSearchParams(unitListQuery({ state: "deployed", kind: "", q: " 3567 " }));
    expect(q.get("state")).toBe("deployed");
    expect(q.has("kind")).toBe(false);
    expect(q.get("q")).toBe("3567");
    expect(q.get("limit")).toBe("1000");
  });
});

describe("flattenPlaces", () => {
  it("orders roots by name with their sites nested below", () => {
    const out = flattenPlaces([
      place("s2", "Zeta site", "c1"),
      place("c2", "Beta"),
      place("c1", "Acme"),
      place("s1", "Alpha site", "c1"),
    ]);
    expect(out.map(n => [n.place.name, n.depth])).toEqual([
      ["Acme", 0],
      ["Alpha site", 1],
      ["Zeta site", 1],
      ["Beta", 0],
    ]);
  });
  it("treats a place whose parent is not listed as a root", () => {
    const out = flattenPlaces([place("s1", "Orphan", "gone")]);
    expect(out).toEqual([{ place: expect.objectContaining({ id: "s1" }), depth: 0 }]);
  });
  it("descendantIds covers the whole subtree", () => {
    const all = [place("c1", "A"), place("s1", "B", "c1"), place("x", "C", "s1"), place("c2", "D")];
    expect([...descendantIds(all, "c1")].sort()).toEqual(["c1", "s1", "x"]);
  });
});

describe("eventSummary", () => {
  const names = { storage: new Map([["b1", "Bin 1"]]), places: new Map([["p1", "Acme"]]) };
  const ev = (kind: UnitEvent["kind"], payload: Record<string, unknown>): UnitEvent => ({
    id: "e",
    seq: 1,
    unit_id: "u",
    kind,
    payload,
    occurred_at: "2026-01-01T00:00:00Z",
    recorded_at: "2026-01-01T00:00:00Z",
    actor_user_id: null,
    actor_token_id: null,
    station: null,
    idempotency_key: null,
    stock_entry_id: null,
  });
  it.each([
    [ev("state_changed", { from: "tested", to: "deployed" }), "tested → deployed"],
    [ev("fw_flashed", { fw_version: "1.4.2" }), "1.4.2"],
    [ev("moved", { place_id: "p1" }), "to Acme"],
    [ev("removed", { storage_location_id: "b1" }), "from its parent, to Bin 1"],
    [ev("identifier_added", { kind: "imei", value: "356789" }), "IMEI 356789"],
    [ev("modification", { text: "R12 → 10k" }), "R12 → 10k"],
    [ev("test_result", { passed: false }), "failed"],
  ])("%#", (event, text) => {
    expect(eventSummary(event, names)).toBe(text);
  });
});
