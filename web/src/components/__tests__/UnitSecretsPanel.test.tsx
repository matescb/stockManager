// @vitest-environment jsdom
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { MemoryRouter } from "react-router-dom";
import { api } from "@/lib/api";
import type { SecretRecipient, UnitSecretMeta } from "@/lib/unitSecrets";
import UnitSecretsPanel from "../UnitSecretsPanel";

vi.mock("sonner", () => ({ toast: { error: vi.fn(), success: vi.fn() } }));
vi.mock("@/lib/auth", () => ({ useAuth: () => ({ workspaceId: "ws-1", me: null }) }));

const yk = (id: string, name: string, archived_at: string | null = null): SecretRecipient => ({
  id, name, age_recipient: `age1${id}`, added_by: null, created_at: null, archived_at,
});

const secret = (over: Partial<UnitSecretMeta>): UnitSecretMeta => ({
  id: "s-1", unit_id: "u-1", kind: "mcu_key", label: "app", created_at: null,
  created_by: null, superseded_at: null, superseded_by_id: null, current: true,
  recipients: [{ id: "r1", name: "YK safe", age_recipient: "age1r1", archived: false }],
  ...over,
});

function mockApi(secrets: UnitSecretMeta[], recipients: SecretRecipient[]) {
  return vi.spyOn(api, "get").mockImplementation(async (path: string) => {
    if (path.endsWith("/secrets")) return secrets;
    if (path.startsWith("/secret-recipients")) return recipients;
    throw new Error(`unexpected GET ${path}`);
  });
}

function renderPanel() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <UnitSecretsPanel unitId="u-1" code="7K2M9QX4" />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

describe("UnitSecretsPanel", () => {
  it("shows metadata and the decrypt command, never fetching ciphertext", async () => {
    const get = mockApi(
      [
        secret({}),
        secret({ id: "s-0", current: false, superseded_at: "2026-12-01T00:00:00Z" }),
      ],
      [yk("r1", "YK safe"), yk("r2", "YK desk")],
    );
    renderPanel();

    expect(
      await screen.findByText("sm-unit secret get 7K2M9QX4 --kind mcu_key --label app"),
    ).toBeDefined();
    expect(screen.queryByText(/--id s-0/)).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: /Show superseded versions \(1\)/ }));
    expect(screen.getByText("sm-unit secret get 7K2M9QX4 --kind mcu_key --id s-0")).toBeDefined();
    expect(screen.queryByRole("alert")).toBeNull();
    for (const call of get.mock.calls) expect(String(call[0])).not.toContain("ciphertext");
  });

  it("warns when fewer than two recipients are active", async () => {
    mockApi([], [yk("r1", "YK safe")]);
    renderPanel();
    const alert = await screen.findByRole("alert");
    expect(alert.textContent).toContain("Only 1 active recipient");
  });
});
