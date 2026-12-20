import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import type { SerialLinkState } from "@/lib/scan/serialLink";

const store = vi.hoisted(() => {
  const listeners = new Set<() => void>();
  const box = { state: { status: "off", here: false, problem: null } as SerialLinkState };
  return {
    box,
    listeners,
    connect: vi.fn(async () => true),
    disconnect: vi.fn(),
    retry: vi.fn(),
  };
});
vi.mock("@/lib/scan/serialLink", async () => {
  const { useSyncExternalStore } = await import("react");
  return {
    useSerialLink: () =>
      useSyncExternalStore(
        listener => {
          store.listeners.add(listener);
          return () => store.listeners.delete(listener);
        },
        () => store.box.state,
      ),
    connectSerialScanner: store.connect,
    disconnectSerialScanner: store.disconnect,
    retrySerialScanner: store.retry,
  };
});
vi.mock("../TestCode", () => ({
  default: ({ text, format, label }: { text: string; format: string; label: string }) => (
    <div data-testid="code" data-format={format} aria-label={label}>{text}</div>
  ),
}));
const toast = vi.hoisted(() => ({ success: vi.fn(), error: vi.fn() }));
vi.mock("sonner", () => ({ toast }));

import SerialLinkCard from "../SerialLinkCard";

function show(next: Partial<SerialLinkState>) {
  act(() => {
    store.box.state = { status: "off", here: false, problem: null, ...next };
    for (const listener of store.listeners) listener();
  });
}

beforeEach(() => {
  store.box.state = { status: "off", here: false, problem: null };
  vi.clearAllMocks();
});
afterEach(cleanup);

describe("direct connection card", () => {
  it("offers Connect while no scanner is connected, and starts the browser's chooser", () => {
    render(<SerialLinkCard />);
    expect(screen.getByRole("status").textContent).toBe("Not connected");
    expect(screen.queryByRole("button", { name: "Disconnect" })).toBeNull();

    fireEvent.click(screen.getByRole("button", { name: "Connect scanner" }));

    expect(store.connect).toHaveBeenCalledOnce();
  });

  it("says so when the chooser could not be opened", async () => {
    store.connect.mockRejectedValueOnce(new Error("SecurityError"));
    render(<SerialLinkCard />);

    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: "Connect scanner" }));
    });

    expect(toast.error).toHaveBeenCalledWith("Could not open the list of scanners");
  });

  it("shows a connected scanner and lets the user disconnect it", () => {
    render(<SerialLinkCard />);
    show({ status: "connected", here: true });

    expect(screen.getByRole("status").textContent).toBe("Connected");
    expect(screen.queryByRole("button", { name: "Connect scanner" })).toBeNull();
    expect(screen.queryByText(/Another stockManager tab/)).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Disconnect" }));

    expect(store.disconnect).toHaveBeenCalledOnce();
  });

  it("explains that another tab holds the connection", () => {
    render(<SerialLinkCard />);
    show({ status: "connected", here: false });

    expect(screen.getByText(/Another stockManager tab holds the connection/)).toBeTruthy();
  });

  it("tells the user to wake a sleeping scanner and offers to try at once", () => {
    render(<SerialLinkCard />);
    show({ status: "waiting", here: true, problem: "Failed to open serial port." });

    expect(screen.getByRole("status").textContent).toBe("Scanner asleep or out of range");
    expect(screen.getByText(/Pull the trigger to wake the scanner/)).toBeTruthy();
    expect(screen.getByText(/Failed to open serial port\./)).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Try now" }));

    expect(store.retry).toHaveBeenCalledOnce();
  });

  it("says which browsers work when this one cannot connect", () => {
    render(<SerialLinkCard />);
    show({ status: "unsupported" });

    expect(screen.getByText(/Open stockManager in Chrome or Edge/)).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Connect scanner" })).toBeNull();
  });

  it("draws one setting code at a time, as Code 128 with the scanner's command", () => {
    render(<SerialLinkCard />);
    expect(screen.queryByTestId("code")).toBeNull();

    fireEvent.click(screen.getByRole("button", { name: "Bluetooth serial" }));
    expect(screen.getByTestId("code").textContent).toBe("%%SpecCodeAB");
    expect(screen.getByTestId("code").getAttribute("data-format")).toBe("Code128");

    fireEvent.click(screen.getByRole("button", { name: "Bluetooth keyboard" }));
    expect(screen.getAllByTestId("code")).toHaveLength(1);
    expect(screen.getByTestId("code").textContent).toBe("%%SpecCodeAA");

    fireEvent.click(screen.getByRole("button", { name: "Bluetooth keyboard" }));
    expect(screen.queryByTestId("code")).toBeNull();
  });
});
