import { Link, Outlet, useParams } from "react-router-dom";
import { ApiError } from "@/lib/api";
import EntityHeader from "@/components/EntityHeader";
import SubNav from "@/components/SubNav";
import PrintLabelButton from "@/routes/labels/PrintLabelButton";
import { usePartNames, useUnit } from "./data";
import { UNIT_TABS } from "./tabs";
import { STATE_PILL } from "./types";
import type { UnitOutletContext } from "./context";

/** `/units/:unitId` — header, tab strip, and the active tab. */
export default function UnitDetail() {
  const { unitId } = useParams<{ unitId: string }>();
  const { data: unit, isError, error } = useUnit(unitId);
  const parts = usePartNames(unit ? [unit.part_id] : []);

  if (isError) {
    return (
      <div className="text-danger text-sm p-4">
        {error instanceof ApiError && error.status === 404
          ? "Unit not found."
          : `Failed to load unit. ${error instanceof ApiError ? error.userMessage : ""}`}
      </div>
    );
  }
  if (!unit) return <div className="text-muted">Loading…</div>;

  const part = unit.part_id ? parts.get(unit.part_id) : undefined;
  const title = unit.code ?? unit.id;
  return (
    <div>
      <EntityHeader
        breadcrumb={<Link to="/units" className="hover:underline">Units</Link>}
        title={<span className="font-mono">{title}</span>}
        subtitle={
          <span className="inline-flex flex-wrap items-center gap-2">
            {part ? (
              <Link to={`/parts/${part.id}/info`} className="text-accent hover:underline">
                {part.name}
              </Link>
            ) : (
              <span className="text-muted">No part</span>
            )}
            <span>{unit.kind}</span>
            <span className={`pill ${STATE_PILL[unit.state] ?? ""}`}>{unit.state}</span>
          </span>
        }
        stats={[
          { label: "Firmware", value: unit.fw_version ?? "—" },
          { label: "HW revision", value: unit.hw_revision ?? "—" },
          { label: "Contains", value: unit.children.length },
        ]}
        actions={
          <PrintLabelButton entityType="unit" entityId={unit.id} entityName={title} />
        }
      />
      <SubNav items={UNIT_TABS.map(t => ({ to: `/units/${unit.id}/${t.path}`, label: t.label }))} />
      <Outlet key={unit.id} context={{ unit } satisfies UnitOutletContext} />
    </div>
  );
}
