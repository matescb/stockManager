import { describe, expect, it } from "vitest";
import { codeFromScan, normalizeUnitCode } from "./unitCode";

describe("normalizeUnitCode", () => {
  it("upper-cases, drops separators and applies the Crockford aliases", () => {
    expect(normalizeUnitCode("7k2m-9qx4")).toBe("7K2M9QX4");
    expect(normalizeUnitCode(" ab_cd ")).toBe("ABCD");
    expect(normalizeUnitCode("IOL0")).toBe("1010");
  });
});

describe("codeFromScan", () => {
  it("accepts a bare code and a label URL", () => {
    expect(codeFromScan("7K2M-9QX4")).toBe("7K2M9QX4");
    expect(codeFromScan("https://parts.example/c/7k2m9qx4")).toBe("7K2M9QX4");
  });

  it("rejects text that is not a code", () => {
    expect(codeFromScan("UUUU")).toBeNull(); // U is not Crockford
    expect(codeFromScan("AB")).toBeNull(); // too short
    expect(codeFromScan("[)>\u001e06\u001dP123")).toBeNull(); // a bag code
  });
});
