import { describe, expect, it } from "vitest";
import { heldReason, mediaLabel, rollForKind, rowsFor } from "../stickers";
import { bareStickerCode } from "@/routes/storage/boxScan/scanCode";

describe("blank sticker helpers", () => {
  it("counts printer rows per roll: one sticker per bag row, six board labels per row", () => {
    expect(rowsFor("bag", 5)).toBe(5);
    expect(rowsFor("board", 6)).toBe(1);
    expect(rowsFor("board", 7)).toBe(2);
    expect(rowsFor("board", 0)).toBe(0);
  });

  it("names the rolls by their media key", () => {
    expect(rollForKind("board").key).toBe("10x5x6");
    expect(rollForKind("bag").key).toBe("25x25x1");
    expect(mediaLabel("10x5x6")).toContain("6 across");
    expect(mediaLabel("40x20x1")).toBe("40x20x1");
    expect(mediaLabel(null)).toBe("any roll");
  });

  it("finds the held reason of a queued batch", () => {
    expect(heldReason(null)).toBeNull();
    expect(heldReason({ rows: 1, jobs: [{ id: "j", status: "queued", error: null }] })).toBeNull();
    expect(
      heldReason({ rows: 1, jobs: [{ id: "j", status: "queued", error: "waiting for media 10x5x6" }] }),
    ).toBe("waiting for media 10x5x6");
  });
});

describe("bareStickerCode", () => {
  it("accepts 8 characters, optionally split 4-4, upper-cased", () => {
    expect(bareStickerCode("AB3Q7K2M")).toBe("AB3Q7K2M");
    expect(bareStickerCode(" ab3q-7k2m ")).toBe("AB3Q7K2M");
    expect(bareStickerCode("AB3Q 7K2M")).toBe("AB3Q7K2M");
  });

  it("refuses anything else", () => {
    expect(bareStickerCode("GRM188R71H104KA93D")).toBeNull();
    expect(bareStickerCode("AB3Q7K2")).toBeNull();
    expect(bareStickerCode("https://x/c/AB3Q7K2M")).toBeNull();
    expect(bareStickerCode("[)>06")).toBeNull();
  });
});
