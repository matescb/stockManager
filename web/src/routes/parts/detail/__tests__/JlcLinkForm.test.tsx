/** @vitest-environment jsdom */
import { beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { toast } from "sonner";
import { api } from "@/lib/api";
import { JlcLinkForm } from "../JlcLinkForm";

vi.mock("@/lib/auth", () => ({ useAuth: () => ({ workspaceId: "ws-1" }) }));
vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));

function renderForm(credentials: { provider: string; has_api_key: boolean }[]) {
  vi.spyOn(api, "get").mockResolvedValue({ provider_credentials: credentials });
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const onLinked = vi.fn();
  render(
    <QueryClientProvider client={client}>
      <JlcLinkForm partId="p-1" link={undefined} onLinked={onLinked} />
    </QueryClientProvider>,
  );
  return { onLinked };
}

beforeEach(() => {
  cleanup();
  vi.restoreAllMocks();
  vi.clearAllMocks();
});

describe("JlcLinkForm", () => {
  it("stays hidden when the workspace has no JLCPCB keys", async () => {
    renderForm([{ provider: "mouser", has_api_key: true }]);
    await waitFor(() => expect(api.get).toHaveBeenCalled());
    expect(screen.queryByLabelText("JLC C-number")).toBeNull();
  });

  it("links by C-number through the refresh route", async () => {
    const post = vi.spyOn(api, "post").mockResolvedValue({ found: true });
    const user = userEvent.setup();
    const { onLinked } = renderForm([{ provider: "jlcpcb", has_api_key: true }]);

    const input = await screen.findByLabelText("JLC C-number");
    const button = screen.getByRole("button", { name: "Link" });
    await user.type(input, "c15");
    await user.clear(input);
    await user.type(input, "x1525");
    expect(button.hasAttribute("disabled")).toBe(true);
    await user.clear(input);
    await user.type(input, " c1525 ");
    await user.click(button);

    await waitFor(() => {
      expect(post).toHaveBeenCalledWith(
        "/parts/p-1/refresh-from-provider?provider=jlcpcb&external_id=C1525",
      );
    });
    expect(onLinked).toHaveBeenCalled();
    expect(toast.success).toHaveBeenCalledWith("Linked to JLCPCB C1525.");
  });

  it("says so when JLC does not list the number", async () => {
    vi.spyOn(api, "post").mockResolvedValue({
      found: false,
      message: "no match for JLC C-number C9",
    });
    const user = userEvent.setup();
    const { onLinked } = renderForm([{ provider: "jlcpcb", has_api_key: true }]);

    await user.type(await screen.findByLabelText("JLC C-number"), "C9");
    await user.click(screen.getByRole("button", { name: "Link" }));

    await waitFor(() => expect(toast.error).toHaveBeenCalledWith("no match for JLC C-number C9"));
    expect(onLinked).not.toHaveBeenCalled();
  });
});
