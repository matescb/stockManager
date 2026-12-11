// @vitest-environment jsdom
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { api } from "@/lib/api";
import { ConfirmDialogProvider } from "@/components/ConfirmDialog";
import type { PartCategory } from "@/types";
import { CategoryCadPanel } from "../CategoryCad";

vi.mock("sonner", () => ({
  toast: { error: vi.fn(), success: vi.fn() },
}));

vi.mock("@/lib/auth", () => ({
  useAuth: () => ({ workspaceId: "ws-1" }),
}));

const ROOT_ID = "11111111-1111-4111-8111-111111111111";
const LEAF_ID = "22222222-2222-4222-8222-222222222222";
const SYMBOL_C = "33333333-3333-4333-8333-333333333333";
const SYMBOL_CP = "44444444-4444-4444-8444-444444444444";
const FP_0402 = "55555555-5555-4555-8555-555555555555";
const FP_0603 = "66666666-6666-4666-8666-666666666666";

function category(overrides: Partial<PartCategory>): PartCategory {
  return {
    id: LEAF_ID,
    name: "Ceramic",
    description: null,
    sort_order: 0,
    refdes_prefix: "C",
    default_symbol_ref: null,
    default_footprint_ref: null,
    default_symbol_id: SYMBOL_C,
    footprint_filters: null,
    value_template: null,
    kicad_fields: null,
    list_columns: null,
    list_sort: null,
    library_slug: "ceramic",
    parent_id: ROOT_ID,
    archived_at: null,
    ...overrides,
  };
}

const categories: PartCategory[] = [
  category({ id: ROOT_ID, name: "Capacitors", parent_id: null, default_symbol_id: null }),
  category({}),
];

const entry = (id: string, name: string, source = "canonical") => ({
  id,
  name,
  sha256: "a".repeat(64),
  size_bytes: 100,
  source,
  category_id: null,
  archived_at: null,
});

const symbols = [entry(SYMBOL_C, "C"), entry(SYMBOL_CP, "C_Polarized")];
const footprints = [entry(FP_0402, "C_0402_1005Metric"), entry(FP_0603, "C_0603_1608Metric")];

const packageMap = [
  {
    package: "0402",
    footprint_id: FP_0402,
    footprint_name: "C_0402_1005Metric",
    footprint_ref: "PCM_SM_ceramic:C_0402_1005Metric",
    footprint_archived: false,
    footprint_source: "canonical",
    category_id: LEAF_ID,
    inherited: false,
  },
  {
    package: "0603",
    footprint_id: FP_0603,
    footprint_name: "C_0603_1608Metric",
    footprint_ref: "PCM_SM_capacitors:C_0603_1608Metric",
    footprint_archived: false,
    footprint_source: "canonical",
    category_id: ROOT_ID,
    inherited: true,
  },
];

function mockReads() {
  return vi.spyOn(api.parsed, "get").mockImplementation((path: string) => {
    const bare = path.split("?")[0];
    if (bare === "/categories") return Promise.resolve(categories);
    if (bare === "/eda/symbols") return Promise.resolve(symbols);
    if (bare === "/eda/footprints") return Promise.resolve(footprints);
    if (bare === `/categories/${LEAF_ID}/package-footprints`) return Promise.resolve(packageMap);
    throw new Error(`unexpected GET ${path}`);
  });
}

function renderPanel() {
  const client = new QueryClient({
    defaultOptions: { mutations: { retry: false }, queries: { retry: false } },
  });
  render(
    <QueryClientProvider client={client}>
      <ConfirmDialogProvider>
        <CategoryCadPanel category={categories[1]} />
      </ConfirmDialogProvider>
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  cleanup();
  localStorage.clear();
  vi.restoreAllMocks();
  vi.clearAllMocks();
});

describe("CategoryCadPanel", () => {
  it("shows the hosted default symbol and the effective package map", async () => {
    mockReads();
    renderPanel();

    const select = (await screen.findByLabelText("Hosted default symbol")) as HTMLSelectElement;
    await waitFor(() => expect(select.value).toBe(SYMBOL_C));

    const table = await screen.findByRole("table");
    expect(await within(table).findByText("0402")).toBeDefined();
    expect(within(table).getByText("PCM_SM_ceramic:C_0402_1005Metric")).toBeDefined();
    // The inherited row says where it comes from and cannot be removed here.
    expect(within(table).getByText("inherited from Capacitors")).toBeDefined();
    expect(within(table).getAllByRole("button", { name: /Remove/ })).toHaveLength(1);
  });

  it("sets the default symbol with a PATCH of that one field", async () => {
    mockReads();
    const patch = vi.spyOn(api, "patch").mockResolvedValue(categories[1]);
    renderPanel();

    const select = (await screen.findByLabelText("Hosted default symbol")) as HTMLSelectElement;
    await screen.findByRole("option", { name: "C_Polarized (canonical)" });
    fireEvent.change(select, { target: { value: SYMBOL_CP } });
    fireEvent.click(screen.getByRole("button", { name: "Save symbol" }));

    await waitFor(() => expect(patch).toHaveBeenCalledTimes(1));
    expect(patch).toHaveBeenCalledWith(`/categories/${LEAF_ID}`, {
      default_symbol_id: SYMBOL_CP,
    });
  });

  it("clears the default symbol with an explicit null", async () => {
    mockReads();
    const patch = vi.spyOn(api, "patch").mockResolvedValue(categories[1]);
    renderPanel();

    const select = (await screen.findByLabelText("Hosted default symbol")) as HTMLSelectElement;
    await waitFor(() => expect(select.value).toBe(SYMBOL_C));
    fireEvent.change(select, { target: { value: "" } });
    fireEvent.click(screen.getByRole("button", { name: "Save symbol" }));

    await waitFor(() => expect(patch).toHaveBeenCalledTimes(1));
    expect(patch).toHaveBeenCalledWith(`/categories/${LEAF_ID}`, { default_symbol_id: null });
  });

  it("maps a package with a PUT on the encoded package path", async () => {
    mockReads();
    const put = vi.spyOn(api, "put").mockResolvedValue({ ...packageMap[0], outcome: "created" });
    renderPanel();

    await screen.findByRole("table");
    await screen.findByRole("option", { name: "C_0603_1608Metric (canonical)" });
    fireEvent.change(screen.getByLabelText("Package to map"), { target: { value: " SOD-123F " } });
    fireEvent.change(screen.getByLabelText("Footprint to map"), { target: { value: FP_0603 } });
    fireEvent.click(screen.getByRole("button", { name: "Map package" }));

    await waitFor(() => expect(put).toHaveBeenCalledTimes(1));
    expect(put).toHaveBeenCalledWith(
      `/categories/${LEAF_ID}/package-footprints/SOD-123F`,
      { footprint_id: FP_0603 },
    );
  });

  it("refuses an empty package or footprint without calling the server", async () => {
    mockReads();
    const put = vi.spyOn(api, "put");
    renderPanel();

    await screen.findByRole("table");
    fireEvent.click(screen.getByRole("button", { name: "Map package" }));
    expect(await screen.findByText("Pick a package and a footprint.")).toBeDefined();
    expect(put).not.toHaveBeenCalled();
  });

  it("removes this category's own entry after confirming", async () => {
    mockReads();
    const del = vi.spyOn(api, "delete").mockResolvedValue(null);
    renderPanel();

    const table = await screen.findByRole("table");
    fireEvent.click(await within(table).findByRole("button", { name: "Remove 0402" }));
    const dialog = await screen.findByRole("dialog");
    fireEvent.click(within(dialog).getByRole("button", { name: "Remove" }));

    await waitFor(() => expect(del).toHaveBeenCalledTimes(1));
    expect(del).toHaveBeenCalledWith(`/categories/${LEAF_ID}/package-footprints/0402`);
  });

  it("loads an own entry into the form for re-pointing", async () => {
    mockReads();
    renderPanel();

    const table = await screen.findByRole("table");
    fireEvent.click(await within(table).findByRole("button", { name: "Edit 0402" }));
    expect((screen.getByLabelText("Package to map") as HTMLInputElement).value).toBe("0402");
    expect((screen.getByLabelText("Footprint to map") as HTMLSelectElement).value).toBe(FP_0402);
  });
});
