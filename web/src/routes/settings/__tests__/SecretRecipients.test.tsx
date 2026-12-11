// @vitest-environment jsdom
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { MemoryRouter } from "react-router-dom";
import { api } from "@/lib/api";
import { ConfirmDialogProvider } from "@/components/ConfirmDialog";
import type { SecretRecipient } from "@/lib/unitSecrets";
import SecretRecipientsSettings from "../SecretRecipients";

vi.mock("sonner", () => ({ toast: { error: vi.fn(), success: vi.fn() } }));
vi.mock("@/lib/auth", () => ({
  useAuth: () => ({
    workspaceId: "ws-1",
    me: { user: { id: "user-1", email: "me@x.com", name: "Me" }, workspaces: [] },
  }),
}));

const yk = (id: string, name: string): SecretRecipient => ({
  id, name, age_recipient: `age1yubikey1${id}`, added_by: "user-1",
  created_at: "2026-12-01T10:00:00+00:00", archived_at: null,
});

function mockGet(recipients: SecretRecipient[], role: string) {
  return vi.spyOn(api, "get").mockImplementation(async (path: string) => {
    if (path.startsWith("/workspaces/members")) return [{ user_id: "user-1", role }];
    if (path.startsWith("/secret-recipients")) return recipients;
    throw new Error(`unexpected GET ${path}`);
  });
}

function renderPage() {
  const client = new QueryClient({
    defaultOptions: { mutations: { retry: false }, queries: { retry: false } },
  });
  render(
    <QueryClientProvider client={client}>
      <ConfirmDialogProvider>
        <MemoryRouter>
          <SecretRecipientsSettings />
        </MemoryRouter>
      </ConfirmDialogProvider>
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

describe("SecretRecipientsSettings", () => {
  it("warns when fewer than two recipients are active", async () => {
    mockGet([yk("a", "YK safe")], "owner");
    renderPage();
    expect(await screen.findByText("Only one recipient")).toBeDefined();
  });

  it("shows no warning with two recipients", async () => {
    mockGet([yk("a", "YK safe"), yk("b", "YK desk")], "owner");
    renderPage();
    await screen.findByText("YK desk");
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("lets an admin add a recipient", async () => {
    mockGet([], "admin");
    const post = vi.spyOn(api, "post").mockResolvedValue(yk("c", "New"));
    renderPage();
    await screen.findByText("Add a recipient");
    fireEvent.change(screen.getByLabelText("Name"), { target: { value: "YK spare" } });
    fireEvent.change(screen.getByLabelText("age recipient"), {
      target: { value: "age1yubikey1qxyz" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Add recipient" }));
    await waitFor(() =>
      expect(post).toHaveBeenCalledWith("/secret-recipients", {
        name: "YK spare",
        age_recipient: "age1yubikey1qxyz",
      }),
    );
  });

  it("hides add and archive from a member", async () => {
    mockGet([yk("a", "YK safe"), yk("b", "YK desk")], "member");
    renderPage();
    await screen.findByText("YK desk");
    expect(screen.queryByText("Add a recipient")).toBeNull();
    expect(screen.queryByRole("button", { name: "Archive" })).toBeNull();
  });
});
