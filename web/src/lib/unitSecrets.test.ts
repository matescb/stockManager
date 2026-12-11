import { describe, expect, it } from "vitest";
import { decryptCommand, shellQuote, type UnitSecretMeta } from "./unitSecrets";

const base: UnitSecretMeta = {
  id: "11111111-1111-4111-8111-111111111111",
  unit_id: "u-1",
  kind: "mcu_key",
  label: "app",
  created_at: null,
  created_by: null,
  superseded_at: null,
  superseded_by_id: null,
  current: true,
  recipients: [],
};

describe("decryptCommand", () => {
  it("picks a current version by kind and label", () => {
    expect(decryptCommand("7K2M9QX4", base)).toBe(
      "sm-unit secret get 7K2M9QX4 --kind mcu_key --label app",
    );
  });

  it("quotes an empty or spaced label", () => {
    expect(decryptCommand("7K2M9QX4", { ...base, label: "" })).toBe(
      "sm-unit secret get 7K2M9QX4 --kind mcu_key --label ''",
    );
    expect(decryptCommand("7K2M9QX4", { ...base, label: "it's boot" })).toBe(
      `sm-unit secret get 7K2M9QX4 --kind mcu_key --label 'it'"'"'s boot'`,
    );
  });

  it("picks a superseded version by id", () => {
    const old = { ...base, current: false, superseded_at: "2026-12-01T00:00:00Z" };
    expect(decryptCommand("7K2M9QX4", old)).toBe(
      `sm-unit secret get 7K2M9QX4 --kind mcu_key --id ${base.id}`,
    );
  });

  it("leaves plain words unquoted and quotes shell metacharacters", () => {
    expect(shellQuote("abc-1.2")).toBe("abc-1.2");
    expect(shellQuote("$(rm -rf)")).toBe("'$(rm -rf)'");
  });
});
