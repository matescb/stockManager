import { describe, expect, it } from "vitest";
import { heldFromState, heldKey, MAX_HELD } from "./heldScans";
import { bindLabel, bindTargetFor } from "./stickerBind";
import type { IntakeRow } from "./intakeRows";

describe("heldFromState", () => {
  it("reads the bags the Receive page handed over", () => {
    const heldScans = [
      { kind: "label", raw: "[)>x", label: "LM358" },
      { kind: "sticker", code: "AB3Q7K2M", label: "Blank sticker AB3Q7K2M" },
    ];
    expect(heldFromState({ heldScans })).toEqual(heldScans);
  });

  it("ignores state that is not a hand-over, and entries of the wrong shape", () => {
    expect(heldFromState(null)).toEqual([]);
    expect(heldFromState("x")).toEqual([]);
    expect(heldFromState({ queuedScan: "x" })).toEqual([]);
    expect(heldFromState({ heldScans: "x" })).toEqual([]);
    expect(
      heldFromState({
        heldScans: [null, { kind: "label", label: "no raw" }, { kind: "sticker", code: "", label: "x" }, { kind: "box", raw: "x", label: "x" }],
      }),
    ).toEqual([]);
  });

  it("never takes more than the page holds", () => {
    const heldScans = Array.from({ length: MAX_HELD + 5 }, (_, i) => ({ kind: "label", raw: `r${i}`, label: `l${i}` }));
    expect(heldFromState({ heldScans })).toHaveLength(MAX_HELD);
  });

  it("tells a sticker from a label with the same text", () => {
    expect(heldKey({ kind: "sticker", code: "AB3Q7K2M", label: "" })).not.toBe(
      heldKey({ kind: "label", raw: "AB3Q7K2M", label: "" }),
    );
  });
});

describe("bindTargetFor", () => {
  const part = { id: "p1", name: "LM358", mpn: "LM358", manufacturer: null, description: null };
  const saved: IntakeRow = {
    id: "bag", mpn: "LM358", quantity: 100, sig: "s", lotName: "Lot AAA", phase: "saved",
    result: { status: "added", lot_id: "l1", part, part_created: false },
  };
  const older: IntakeRow = { ...saved, id: "older", result: { ...saved.result!, lot_id: "l0" } };
  const sticker: IntakeRow = {
    id: "st", mpn: "", quantity: 0, code: "AB3Q7K2M", afterRowId: "bag", phase: "needs_mpn",
    resolve: { status: "blank_code", part: null, bag: null, provider: null },
  };

  it("offers the bag that was scanned just before a blank sticker", () => {
    expect(bindTargetFor([sticker, saved, older], sticker)).toBe(saved);
  });

  it("never moves the offer to an older bag when that bag leaves the list", () => {
    expect(bindTargetFor([sticker, older], sticker)).toBeNull();
  });

  it("offers nothing until that bag is saved", () => {
    expect(bindTargetFor([sticker, { ...saved, phase: "error" }, older], sticker)).toBeNull();
    expect(bindTargetFor([sticker, { ...saved, phase: "saving" }], sticker)).toBeNull();
  });

  it("offers nothing for a sticker with no bag before it on this page", () => {
    const first = { ...sticker, afterRowId: undefined };
    expect(bindTargetFor([first, saved], first)).toBeNull();
  });

  it("offers nothing when the bag already has a sticker", () => {
    expect(bindTargetFor([sticker, { ...saved, boundCode: "ZZZZ9999" }], sticker)).toBeNull();
    expect(bindTargetFor([sticker, { ...saved, code: "ZZZZ9999" }], sticker)).toBeNull();
  });

  it("offers nothing once the sticker has its part, or is not blank", () => {
    const named = { ...sticker, mpn: "LM358" };
    expect(bindTargetFor([named, saved], named)).toBeNull();
    const bound = { ...sticker, resolve: { ...sticker.resolve!, status: "code_not_bag" as const } };
    expect(bindTargetFor([bound, saved], bound)).toBeNull();
    expect(bindTargetFor([saved], saved)).toBeNull();
  });

  it("names the bag by part, lot and count", () => {
    expect(bindLabel(saved)).toBe("LM358 · Lot AAA · qty 100");
    expect(bindLabel({ id: "m", mpn: "NE555", quantity: 0, phase: "saved" })).toBe("NE555");
  });
});
