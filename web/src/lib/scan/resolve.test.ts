import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { bagSignature } from "@/lib/bagCode";

const get = vi.hoisted(() => vi.fn());
vi.mock("@/lib/api", () => {
  class ApiError extends Error {
    status: number;
    constructor(status: number) {
      super(`HTTP ${status}`);
      this.status = status;
    }
  }
  return { api: { get }, ApiError };
});

import { ApiError } from "@/lib/api";
import { codeFromLabelUrl, isBagLabel, resolveScan, scanQuery } from "./resolve";

const LABEL = "[)>\x1e06\x1d1PRC0402FR-0710KL\x1dQ100\x1d1TLOT7\x1e\x04";

function asked(): URLSearchParams {
  const url = get.mock.calls.at(-1)?.[0] as string;
  expect(url.startsWith("/scan/resolve?")).toBe(true);
  return new URLSearchParams(url.slice(url.indexOf("?") + 1));
}

// Braces matter: a hook that returns a function (mockReset returns the mock)
// has it called as the test's teardown.
beforeEach(() => {
  get.mockReset();
});
afterEach(() => vi.useRealTimers());

describe("scanQuery", () => {
  it("sends the app's own label URL as a code and lets the server check the host", async () => {
    expect((await scanQuery(" https://parts.example/c/AB12CD34 ")).query).toEqual({
      code: "https://parts.example/c/AB12CD34",
    });
    expect(codeFromLabelUrl("https://parts.example/c/AB12CD34/")).toBe("AB12CD34");
  });

  it("asks nothing for somebody else's web link, an empty scan or an absurdly long one", async () => {
    expect((await scanQuery("https://www.mouser.com/ProductDetail/123")).query).toBeNull();
    expect((await scanQuery("   ")).query).toBeNull();
    expect((await scanQuery("x".repeat(201))).query).toBeNull();
  });

  it("sends plain text both as a code and as a part number", async () => {
    expect((await scanQuery("AB12CD34")).query).toEqual({ code: "AB12CD34", mpn: "AB12CD34" });
  });

  it("sends a bag label as its signature and part number, never as raw text", async () => {
    const { query, bag } = await scanQuery(LABEL);
    expect(query).toEqual({ bag_signature: await bagSignature(LABEL), mpn: "RC0402FR-0710KL" });
    expect(bag?.quantity).toBe(100);
    expect(isBagLabel(LABEL)).toBe(true);
    expect(isBagLabel("RC0402FR-0710KL")).toBe(false);
  });
});

describe("resolveScan", () => {
  it("opens the object a code names", async () => {
    get.mockResolvedValue({
      kind: "object", code: "AB12CD34", entity_type: "storage_location", entity_id: "box-1", name: "Box 3",
    });
    expect(await resolveScan("AB12CD34")).toEqual({
      kind: "object", path: "/storage/box-1/info", label: "Box 3", entityType: "storage_location",
      entityId: "box-1", code: "AB12CD34",
    });
    expect(asked().get("code")).toBe("AB12CD34");
  });

  it("opens the assign page for a blank sticker", async () => {
    get.mockResolvedValue({ kind: "blank_code", code: "AB12CD34", label_kind: "bag" });
    expect(await resolveScan("AB12CD34")).toMatchObject({ kind: "blank_code", path: "/c/AB12CD34" });
  });

  it("opens a known bag's lot and names the part and the lot", async () => {
    get.mockResolvedValue({
      kind: "bag", entity_type: "lot", entity_id: "lot-1", name: "10k 0402",
      part: { id: "p-1", name: "10k 0402", mpn: "RC0402FR-0710KL" }, lot_id: "lot-1", lot_name: "LOT7",
    });
    expect(await resolveScan(LABEL)).toEqual({
      kind: "bag", path: "/lots/lot-1/info", label: "10k 0402 — LOT7", entityType: "lot", entityId: "lot-1",
    });
    expect(asked().get("mpn")).toBe("RC0402FR-0710KL");
    expect(asked().get("code")).toBeNull();
  });

  it("offers the label's part number, not the raw label, for an unknown bag", async () => {
    get.mockResolvedValue({ kind: "unknown" });
    const target = await resolveScan(LABEL);
    expect(target).toMatchObject({ kind: "unknown", text: "RC0402FR-0710KL" });
  });

  it("treats an object type this build cannot open as unknown", async () => {
    get.mockResolvedValue({ kind: "object", code: "AB12CD34", entity_type: "starship", entity_id: "x", name: "X" });
    expect((await resolveScan("AB12CD34")).kind).toBe("unknown");
  });

  it("makes no request for a foreign link", async () => {
    expect(await resolveScan("https://example.org/datasheet.pdf")).toMatchObject({ kind: "unknown" });
    expect(get).not.toHaveBeenCalled();
  });

  it("keeps a scan and asks again when rate limited", async () => {
    vi.useFakeTimers();
    get
      .mockRejectedValueOnce(new ApiError(429, null, "slow down"))
      .mockResolvedValueOnce({ kind: "part", entity_type: "part", entity_id: "p-1", name: "LM358", part: {} });
    const pending = resolveScan("LM358DR");
    await vi.advanceTimersByTimeAsync(2000);
    expect(await pending).toMatchObject({ kind: "part", path: "/parts/p-1/info" });
    expect(get).toHaveBeenCalledTimes(2);
  });

  it("gives up on any other error", async () => {
    get.mockRejectedValueOnce(new ApiError(500, null, "boom"));
    const outcome = await resolveScan("LM358DR").then(
      () => "resolved",
      (err: unknown) => (err instanceof ApiError ? err.status : "other"),
    );
    expect(outcome).toBe(500);
    expect(get.mock.calls).toHaveLength(1);
  });

  it("stops retrying when the caller goes away", async () => {
    vi.useFakeTimers();
    get.mockRejectedValue(new ApiError(429, null, "slow down"));
    const controller = new AbortController();
    const outcome = resolveScan("LM358DR", { signal: controller.signal }).then(
      () => "resolved",
      () => "stopped",
    );
    await vi.advanceTimersByTimeAsync(200);
    controller.abort(new Error("gone"));
    expect(await outcome).toBe("stopped");
    await vi.advanceTimersByTimeAsync(20_000);
    expect(get.mock.calls).toHaveLength(1);
  });
});
