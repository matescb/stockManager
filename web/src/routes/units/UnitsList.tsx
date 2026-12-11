import { useMemo, useState, type FormEvent } from "react";
import { NavLink, useNavigate, useSearchParams } from "react-router-dom";
import { Cpu } from "lucide-react";
import { toast } from "sonner";
import { api, ApiError } from "@/lib/api";
import { DataTable } from "@/components/DataTable";
import EmptyState from "@/components/EmptyState";
import QueryStateBoundary from "@/components/QueryStateBoundary";
import { useKeyboardWedge } from "@/components/scanner/useKeyboardWedge";
import { usePartNames, usePlaces, useStorageLocations, useUnits } from "./data";
import {
  STATE_PILL,
  UNIT_KINDS,
  UNIT_STATES,
  type Unit,
  type UnitFilters,
  type UnitDetail,
} from "./types";
import { whereaboutsText } from "./Whereabouts";
import { codeFromScan } from "./scan";

/** Units ↔ Places switch shown above both lists. */
export function UnitsAreaNav({ children }: { children?: React.ReactNode }) {
  const cls = ({ isActive }: { isActive: boolean }) =>
    "btn " + (isActive ? "border-accent/50 text-accent" : "");
  return (
    <div className="flex flex-wrap items-center gap-1 mb-3">
      <NavLink to="/units" end className={cls}>Units</NavLink>
      <NavLink to="/places" className={cls}>Places</NavLink>
      {children}
    </div>
  );
}

/**
 * Open a unit by its code. Typed into the box or delivered by a
 * keyboard-wedge reader while this page is open; both go through
 * `/units/by-code/{code}`, which normalises the code server-side.
 */
function OpenByCode() {
  const nav = useNavigate();
  const [code, setCode] = useState("");
  async function open(raw: string) {
    const value = codeFromScan(raw);
    if (!value) return;
    try {
      const unit = await api.get<UnitDetail>(`/units/by-code/${encodeURIComponent(value)}`);
      nav(`/units/${unit.id}/overview`);
    } catch (e) {
      toast.error(
        e instanceof ApiError && e.status === 404
          ? `No unit is labelled ${value}`
          : e instanceof ApiError
            ? e.userMessage
            : "Lookup failed",
      );
    }
  }
  useKeyboardWedge(raw => void open(raw));
  function submit(e: FormEvent) {
    e.preventDefault();
    void open(code);
  }
  return (
    <form onSubmit={submit} className="flex items-center gap-1 ml-auto">
      <label className="sr-only" htmlFor="unit-open-code">Unit code</label>
      <input
        id="unit-open-code"
        className="input w-40 font-mono"
        placeholder="Scan or type code"
        value={code}
        onChange={e => setCode(e.target.value)}
      />
      <button type="submit" className="btn">Open</button>
    </form>
  );
}

function FilterSelect({
  id,
  label,
  value,
  onChange,
  options,
}: {
  id: string;
  label: string;
  value: string;
  onChange: (v: string) => void;
  options: { value: string; label: string }[];
}) {
  return (
    <div>
      <label className="label" htmlFor={id}>{label}</label>
      <select id={id} className="input" value={value} onChange={e => onChange(e.target.value)}>
        <option value="">All</option>
        {options.map(o => (
          <option key={o.value} value={o.value}>{o.label}</option>
        ))}
      </select>
    </div>
  );
}

const FILTER_KEYS = ["state", "kind", "part_id", "place_id", "q"] as const;

export default function UnitsList() {
  const nav = useNavigate();
  // Filters live in the URL so a filtered list can be bookmarked and the
  // Places page can link to "units at this place".
  const [params, setParams] = useSearchParams();
  const filters: UnitFilters = useMemo(() => {
    const f: Record<string, string> = {};
    for (const k of FILTER_KEYS) f[k] = params.get(k) ?? "";
    return f as UnitFilters;
  }, [params]);
  const [qDraft, setQDraft] = useState(filters.q ?? "");
  function setFilter(key: (typeof FILTER_KEYS)[number], value: string) {
    const next = new URLSearchParams(params);
    if (value) next.set(key, value);
    else next.delete(key);
    setParams(next, { replace: true });
  }

  const query = useUnits(filters);
  const rows = useMemo(() => query.data ?? [], [query.data]);
  const { data: storageList } = useStorageLocations();
  const { data: placeList } = usePlaces();
  const storage = useMemo(() => new Map((storageList ?? []).map(s => [s.id, s])), [storageList]);
  const places = useMemo(() => new Map((placeList ?? []).map(p => [p.id, p])), [placeList]);
  const unitsById = useMemo(() => new Map(rows.map(u => [u.id, u])), [rows]);
  const parts = usePartNames(rows.map(u => u.part_id));
  const partOptions = useMemo(
    () => Array.from(parts.entries()).map(([id, p]) => ({ value: id, label: p.name })),
    [parts],
  );
  const lookups = { storage, places };

  return (
    <div>
      <UnitsAreaNav>
        <OpenByCode />
      </UnitsAreaNav>
      <h1 className="page-title mb-3">Units</h1>
      <div className="card p-3 mb-3 grid grid-cols-1 sm:grid-cols-2 md:grid-cols-5 gap-3 items-end">
        <FilterSelect
          id="unit-filter-state"
          label="State"
          value={filters.state ?? ""}
          onChange={v => setFilter("state", v)}
          options={UNIT_STATES.map(s => ({ value: s, label: s }))}
        />
        <FilterSelect
          id="unit-filter-kind"
          label="Kind"
          value={filters.kind ?? ""}
          onChange={v => setFilter("kind", v)}
          options={UNIT_KINDS.map(k => ({ value: k, label: k }))}
        />
        <FilterSelect
          id="unit-filter-part"
          label="Part"
          value={filters.part_id ?? ""}
          onChange={v => setFilter("part_id", v)}
          options={partOptions}
        />
        <FilterSelect
          id="unit-filter-place"
          label="Place"
          value={filters.place_id ?? ""}
          onChange={v => setFilter("place_id", v)}
          options={(placeList ?? []).map(p => ({ value: p.id, label: p.name }))}
        />
        <form
          onSubmit={e => {
            e.preventDefault();
            setFilter("q", qDraft.trim());
          }}
        >
          <label className="label" htmlFor="unit-filter-q">Code or identifier</label>
          <input
            id="unit-filter-q"
            className="input"
            placeholder="IMEI, MCU id, code…"
            value={qDraft}
            onChange={e => setQDraft(e.target.value)}
            onBlur={() => setFilter("q", qDraft.trim())}
          />
        </form>
      </div>
      <QueryStateBoundary query={query} resourceLabel="units">
        <DataTable<Unit>
          rows={rows}
          rowKey={r => r.id}
          tableId="units"
          exportFilename="units"
          searchPlaceholder="Filter this page…"
          onRowClick={r => nav(`/units/${r.id}/overview`)}
          empty={
            <EmptyState
              icon={Cpu}
              title="No units"
              description="Units are boards, devices, modules and SIMs tracked one by one. Flashing and test scripts create them over the API."
            />
          }
          columns={[
            {
              key: "code",
              header: "Serial",
              accessor: r => r.code ?? "",
              render: r => <span className="font-mono">{r.code ?? "—"}</span>,
            },
            {
              key: "part",
              header: "Part",
              accessor: r => (r.part_id ? parts.get(r.part_id)?.name ?? "" : ""),
            },
            { key: "kind", header: "Kind", accessor: r => r.kind, width: "80px" },
            { key: "hw", header: "HW rev", accessor: r => r.hw_revision ?? "", width: "80px" },
            {
              key: "state",
              header: "State",
              accessor: r => r.state,
              render: r => <span className={`pill ${STATE_PILL[r.state] ?? ""}`}>{r.state}</span>,
            },
            { key: "fw", header: "Firmware", accessor: r => r.fw_version ?? "" },
            {
              key: "where",
              header: "Whereabouts",
              accessor: r => whereaboutsText(r, lookups, unitsById),
            },
            {
              key: "parent",
              header: "Parent device",
              accessor: r =>
                r.parent_unit_id ? unitsById.get(r.parent_unit_id)?.code ?? r.parent_unit_id : "",
              render: r =>
                r.parent_unit_id ? (
                  <span className="font-mono">
                    {unitsById.get(r.parent_unit_id)?.code ?? "another unit"}
                  </span>
                ) : (
                  <span className="text-muted">—</span>
                ),
            },
          ]}
        />
      </QueryStateBoundary>
    </div>
  );
}
