// @vitest-environment jsdom
import { cleanup, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import type { EdaFootprint, EdaSymbol, PartEda } from "@/types";
import { describeSlot, PartCadResolution } from "../PartCadResolution";

const SYMBOL_C = "22222222-2222-4222-8222-222222222222";
const FOOTPRINT_C0402 = "33333333-3333-4333-8333-333333333333";

const symbols: EdaSymbol[] = [
  {
    id: SYMBOL_C,
    name: "C",
    sha256: "a".repeat(64),
    size_bytes: 120,
    source: "canonical",
    category_id: null,
    archived_at: null,
  },
];

const footprints: EdaFootprint[] = [
  {
    id: FOOTPRINT_C0402,
    name: "C_0402_1005Metric",
    sha256: "b".repeat(64),
    size_bytes: 240,
    source: "canonical",
    category_id: null,
    archived_at: null,
  },
];

function config(overrides: Partial<PartEda>): PartEda {
  return {
    part_id: "11111111-1111-4111-8111-111111111111",
    symbol_id: null,
    symbol_ref_external: null,
    footprint_id: null,
    footprint_ref_external: null,
    spice_datafile_id: null,
    value: null,
    keywords: null,
    footprint_filters: null,
    exclude_from_bom: false,
    exclude_from_board: false,
    exclude_from_sim: true,
    sim_device: null,
    sim_pins: null,
    sim_params: null,
    ...overrides,
  };
}

afterEach(() => cleanup());

describe("describeSlot", () => {
  it("names the inherited category symbol and its source", () => {
    const slot = describeSlot({
      kind: "symbol",
      source: "category",
      ref: "PCM_SM_capacitors:C",
      packageCode: null,
      ownId: null,
      entries: symbols,
    });
    expect(slot.summary).toBe("Inherited from category: C (canonical)");
    expect(slot.ref).toBe("PCM_SM_capacitors:C");
  });

  it("names the package a package-mapped footprint came from", () => {
    const slot = describeSlot({
      kind: "footprint",
      source: "package_map",
      ref: "PCM_SM_capacitors:C_0402_1005Metric",
      packageCode: "0402",
      ownId: null,
      entries: footprints,
    });
    expect(slot.summary).toBe("From package 0402: C_0402_1005Metric (canonical)");
  });

  it("uses the part's own hosted id rather than a name match", () => {
    const slot = describeSlot({
      kind: "symbol",
      source: "part",
      ref: "PCM_SM_capacitors:C",
      packageCode: null,
      ownId: SYMBOL_C,
      entries: symbols,
    });
    expect(slot.summary).toBe("Set on this part: C (canonical)");
  });

  it("falls back to the entry name when the hosted row is not listed", () => {
    const slot = describeSlot({
      kind: "symbol",
      source: "category",
      ref: "PCM_SM_capacitors:C_Polarized",
      packageCode: null,
      ownId: null,
      entries: symbols,
    });
    expect(slot.summary).toBe("Inherited from category: C_Polarized");
  });

  it("describes a text default and an external ref by their ref", () => {
    expect(
      describeSlot({
        kind: "symbol",
        source: "category_text",
        ref: "Device:R",
        packageCode: null,
        ownId: null,
        entries: symbols,
      }).summary,
    ).toBe("Inherited from category (text default): Device:R");
    expect(
      describeSlot({
        kind: "footprint",
        source: "part_external",
        ref: "Resistor_SMD:R_0402_1005Metric",
        packageCode: null,
        ownId: null,
        entries: footprints,
      }).summary,
    ).toBe("Set on this part (your local KiCad library): Resistor_SMD:R_0402_1005Metric");
  });

  it("says plainly when nothing resolves", () => {
    const slot = describeSlot({
      kind: "footprint",
      source: "none",
      ref: null,
      packageCode: null,
      ownId: null,
      entries: footprints,
    });
    expect(slot.summary).toBe("None: KiCad gets no footprint for this part");
    expect(slot.ref).toBeNull();
  });
});

describe("PartCadResolution", () => {
  it("renders both slots from the EDA record", () => {
    render(
      <PartCadResolution
        config={config({
          symbol_source: "category",
          symbol_ref_resolved: "PCM_SM_capacitors:C",
          footprint_source: "package_map",
          footprint_ref_resolved: "PCM_SM_capacitors:C_0402_1005Metric",
          package_code: "0402",
        })}
        symbols={symbols}
        footprints={footprints}
      />,
    );
    const card = screen.getByRole("region", { name: "Where KiCad gets it from" });
    expect(within(card).getByText("Inherited from category: C (canonical)")).toBeDefined();
    expect(
      within(card).getByText("From package 0402: C_0402_1005Metric (canonical)"),
    ).toBeDefined();
    expect(within(card).getByText("PCM_SM_capacitors:C_0402_1005Metric")).toBeDefined();
  });

  it("renders nothing for a server that does not report the source", () => {
    const { container } = render(
      <PartCadResolution config={config({})} symbols={symbols} footprints={footprints} />,
    );
    expect(container.innerHTML).toBe("");
  });

  it("explains a part with no CAD configuration yet", () => {
    render(<PartCadResolution config={null} symbols={symbols} footprints={footprints} />);
    expect(screen.getByText(/no CAD configuration yet/)).toBeDefined();
  });
});
