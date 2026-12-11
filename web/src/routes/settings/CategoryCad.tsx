/**
 * A category's KiCad defaults: its hosted default SYMBOL and its
 * package -> footprint MAP (parametric CAD phase 1, ADR-0037).
 *
 * A part with no symbol of its own gets the nearest category's hosted
 * default symbol; a part with no footprint of its own gets the footprint
 * its normalised `package` spec maps to on the nearest category that maps
 * it. So this is where the owner changes what a whole class of parts gets
 * in KiCad — edit here, never on each part.
 *
 * - Default symbol: `PATCH /api/categories/{id}` with only
 *   `default_symbol_id` (the PATCH is `exclude_unset`, so nothing else on
 *   the category moves; an explicit null clears it).
 * - Package map: `GET/PUT/DELETE /api/categories/{id}/package-footprints
 *   [/{package}]` (`api/routes/category_cad.py`). The list carries the
 *   category's own rows and the ones it inherits; only its own rows can be
 *   removed here, and mapping an inherited package on this category
 *   overrides it for this subtree.
 *
 * The map is per class: a capacitor `0402` and a resistor `0402` are
 * different footprints with different 3D bodies, even with equal pads.
 */
import { useEffect, useMemo, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";
import { api, ApiError } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import { useApiMutation } from "@/lib/mutations";
import { useWsKey, wsKeyOf } from "@/lib/queryKeys";
import { useCategories } from "@/lib/useCategories";
import {
  CategoryPackageFootprintsListSchema,
  EdaFootprintsListSchema,
  EdaSymbolsListSchema,
  type CategoryPackageFootprint,
} from "@/lib/schemas";
import { useConfirm } from "@/components/ConfirmDialog";
import { DataTable, type Column } from "@/components/DataTable";
import { InlineQueryError } from "@/components/QueryStateBoundary";
import type { PartCategory } from "@/types";

type MapBody = { footprint_id: string };

export function CategoryCadPanel({ category }: { category: PartCategory }) {
  const qc = useQueryClient();
  const confirm = useConfirm();
  const { workspaceId } = useAuth();

  // Same keys and URLs as the part CAD tab, so the two share one cache
  // entry. limit=1000 is the API max; the default 200 would truncate.
  const symbolsQuery = useQuery({
    queryKey: useWsKey("eda", "symbols"),
    queryFn: ({ signal }) =>
      api.parsed.get("/eda/symbols?limit=1000", EdaSymbolsListSchema, { signal }),
  });
  const footprintsQuery = useQuery({
    queryKey: useWsKey("eda", "footprints"),
    queryFn: ({ signal }) =>
      api.parsed.get("/eda/footprints?limit=1000", EdaFootprintsListSchema, { signal }),
  });
  const mapKey = useWsKey("categories", category.id, "package-footprints");
  const mapQuery = useQuery({
    queryKey: mapKey,
    queryFn: ({ signal }) =>
      api.parsed.get(
        `/categories/${category.id}/package-footprints`,
        CategoryPackageFootprintsListSchema,
        { signal },
      ),
  });
  const categoriesQuery = useCategories({ includeArchived: true });

  const categoryNames = useMemo(
    () => new Map((categoriesQuery.data ?? []).map((c) => [c.id, c.name])),
    [categoriesQuery.data],
  );
  const activeSymbols = (symbolsQuery.data ?? []).filter((s) => s.archived_at === null);
  const activeFootprints = (footprintsQuery.data ?? []).filter((f) => f.archived_at === null);

  const [symbolId, setSymbolId] = useState(category.default_symbol_id ?? "");
  useEffect(() => setSymbolId(category.default_symbol_id ?? ""), [category.default_symbol_id]);
  const [pkg, setPkg] = useState("");
  const [footprintId, setFootprintId] = useState("");
  const [err, setErr] = useState<string | null>(null);

  function failed(e: ApiError) {
    const message = e instanceof ApiError ? e.userMessage : "Failed";
    setErr(message);
    toast.error(message);
  }

  function invalidateMap() {
    // Every descendant's inherited rows change too, so drop them all.
    qc.invalidateQueries({ queryKey: wsKeyOf(workspaceId, "categories") });
    // A part's resolved footprint/symbol may have moved.
    qc.invalidateQueries({ queryKey: wsKeyOf(workspaceId, "part") });
  }

  const symbolMutation = useApiMutation<PartCategory, string | null>({
    mutationKey: ["categories", category.id, "default-symbol"],
    mutationFn: (id) =>
      api.patch<PartCategory, { default_symbol_id: string | null }>(
        `/categories/${category.id}`,
        { default_symbol_id: id },
      ),
    onSuccess: () => {
      invalidateMap();
      toast.success("Default symbol saved.");
    },
    onError: failed,
  });

  const mapMutation = useApiMutation<unknown, { pkg: string; body: MapBody }>({
    mutationKey: ["categories", category.id, "package-footprints", "put"],
    mutationFn: ({ pkg: code, body }) =>
      api.put<unknown, MapBody>(
        `/categories/${category.id}/package-footprints/${encodeURIComponent(code)}`,
        body,
      ),
    onSuccess: () => {
      invalidateMap();
      setPkg("");
      setFootprintId("");
      toast.success("Package mapped.");
    },
    onError: failed,
  });

  const removeMutation = useApiMutation<unknown, string>({
    mutationKey: ["categories", category.id, "package-footprints", "delete"],
    mutationFn: (code) =>
      api.delete(
        `/categories/${category.id}/package-footprints/${encodeURIComponent(code)}`,
      ),
    onSuccess: () => {
      invalidateMap();
      toast.success("Package mapping removed.");
    },
    onError: failed,
  });

  function saveSymbol() {
    setErr(null);
    symbolMutation.mutate(symbolId || null);
  }

  function mapPackage(e: React.FormEvent) {
    e.preventDefault();
    setErr(null);
    const code = pkg.trim();
    if (!code || !footprintId) {
      setErr("Pick a package and a footprint.");
      return;
    }
    mapMutation.mutate({ pkg: code, body: { footprint_id: footprintId } });
  }

  async function remove(row: CategoryPackageFootprint) {
    const ok = await confirm({
      title: `Remove package ${row.package}?`,
      message:
        `Parts in "${category.name}" with package ${row.package} fall back to an ` +
        "ancestor's mapping for the same package, if any, else to the " +
        "category's text default footprint.",
      severity: "danger",
      confirmLabel: "Remove",
    });
    if (ok) removeMutation.mutate(row.package);
  }

  const columns: Column<CategoryPackageFootprint>[] = [
    { key: "package", header: "Package", accessor: (r) => r.package },
    {
      key: "footprint",
      header: "Footprint",
      accessor: (r) => r.footprint_name,
      render: (r) => (
        <span>
          {r.footprint_name}
          <span className="pill ml-2 text-xs">{r.footprint_source}</span>
          {r.footprint_archived && <span className="pill ml-1 text-xs">Archived</span>}
        </span>
      ),
    },
    {
      key: "ref",
      header: "KiCad ref",
      accessor: (r) => r.footprint_ref,
      render: (r) => <span className="font-mono text-xs">{r.footprint_ref}</span>,
    },
    {
      key: "where",
      header: "Defined on",
      accessor: (r) =>
        r.inherited
          ? `inherited from ${categoryNames.get(r.category_id) ?? "an ancestor"}`
          : "this category",
    },
    {
      key: "actions",
      header: "",
      render: (r) =>
        r.inherited ? null : (
          <span className="whitespace-nowrap">
            <button
              type="button"
              className="btn btn-sm"
              aria-label={`Edit ${r.package}`}
              onClick={() => {
                setPkg(r.package);
                setFootprintId(r.footprint_id);
              }}
            >
              Edit
            </button>
            <button
              type="button"
              className="btn-danger ml-2 text-xs"
              aria-label={`Remove ${r.package}`}
              disabled={removeMutation.isPending}
              onClick={() => remove(r)}
            >
              Remove
            </button>
          </span>
        ),
    },
  ];

  return (
    <div className="p-4 space-y-4">
      <h2 className="card-title">KiCad defaults: {category.name}</h2>
      <p className="text-sm text-muted">
        Parts in this category (and below) with no symbol or footprint of
        their own get these. Edit them here, not on each part. Each class
        keeps its own footprints: never map a resistor footprint on a
        capacitor category.
      </p>
      {err && <div className="text-danger text-sm">{err}</div>}

      <section className="space-y-2">
        <h3 className="section-title">Default symbol</h3>
        <InlineQueryError query={symbolsQuery} label="symbols" />
        <label className="label" htmlFor="category-cad-symbol">Hosted default symbol</label>
        <div className="flex gap-2">
          <select
            id="category-cad-symbol"
            className="input font-mono"
            value={symbolId}
            onChange={(e) => setSymbolId(e.target.value)}
          >
            <option value="">— none (inherit, or the text default) —</option>
            {activeSymbols.map((s) => (
              <option key={s.id} value={s.id}>{`${s.name} (${s.source})`}</option>
            ))}
          </select>
          <button
            type="button"
            className="btn-primary"
            disabled={symbolMutation.isPending}
            onClick={saveSymbol}
          >
            Save symbol
          </button>
        </div>
        <div className="text-xs text-muted">
          Outranks the text default symbol on the same category. Text default:{" "}
          <code>{category.default_symbol_ref ?? "—"}</code>
        </div>
      </section>

      <section className="space-y-2">
        <h3 className="section-title">Package → footprint</h3>
        <InlineQueryError query={mapQuery} label="package map" />
        <InlineQueryError query={footprintsQuery} label="footprints" />
        {mapQuery.isLoading ? (
          <div className="text-muted text-sm">Loading…</div>
        ) : (
          <DataTable
            rows={mapQuery.data ?? []}
            columns={columns}
            rowKey={(r) => `${r.category_id}:${r.package}`}
            empty="No package is mapped on this category or above it."
          />
        )}
        <form onSubmit={mapPackage} className="flex flex-wrap items-end gap-2">
          <div>
            <label className="label" htmlFor="category-cad-package">Package to map</label>
            <input
              id="category-cad-package"
              className="input font-mono"
              placeholder="0402"
              maxLength={40}
              value={pkg}
              onChange={(e) => setPkg(e.target.value)}
            />
          </div>
          <div className="grow">
            <label className="label" htmlFor="category-cad-footprint">Footprint to map</label>
            <select
              id="category-cad-footprint"
              className="input font-mono"
              value={footprintId}
              onChange={(e) => setFootprintId(e.target.value)}
            >
              <option value="">— pick a hosted footprint —</option>
              {activeFootprints.map((f) => (
                <option key={f.id} value={f.id}>{`${f.name} (${f.source})`}</option>
              ))}
            </select>
          </div>
          <button className="btn-primary" disabled={mapMutation.isPending}>
            Map package
          </button>
        </form>
        <div className="text-xs text-muted">
          The package is normalised before it is stored
          (<code>0402 (1005 Metric)</code> → <code>0402</code>). Mapping a
          package an ancestor already maps overrides it for this category.
        </div>
      </section>
    </div>
  );
}
