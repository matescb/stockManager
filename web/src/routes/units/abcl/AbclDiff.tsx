/**
 * The difference between two ABCL documents — two snapshots, or a
 * snapshot and the live tree. Presentational; the server computes it
 * (`GET /api/units/{id}/abcl/diff`).
 */
import type { AbclDiffResult, AbclItemSummary, AbclSide } from "./types";

function sideLabel(side: AbclSide): string {
  return side.live ? "live" : `v${side.version}`;
}

function show(value: unknown): string {
  if (value === null || value === undefined || value === "") return "—";
  if (typeof value === "string" || typeof value === "number") return String(value);
  if (Array.isArray(value)) {
    return value
      .map((v) =>
        v && typeof v === "object" && "kind" in v && "value" in v
          ? `${(v as { kind: string }).kind}=${(v as { value: string }).value}`
          : v && typeof v === "object" && "text" in v
            ? String((v as { text: string }).text)
            : JSON.stringify(v),
      )
      .join("; ") || "—";
  }
  if (typeof value === "object" && value && "name" in value) {
    return String((value as { name: string | null }).name ?? "—");
  }
  return JSON.stringify(value);
}

function ItemList({ title, items }: { title: string; items: AbclItemSummary[] }) {
  if (!items.length) return null;
  return (
    <section className="mb-3">
      <h3 className="section-title">{title}</h3>
      <ul className="text-sm">
        {items.map((it) => (
          <li key={it.unit_id}>
            <span className="font-mono">{it.serial ?? it.unit_id}</span> · {it.kind}
            {it.part_name ? ` · ${it.part_name}` : ""}
          </li>
        ))}
      </ul>
    </section>
  );
}

export default function AbclDiff({ diff }: { diff: AbclDiffResult }) {
  const empty =
    !diff.added.length && !diff.removed.length && !diff.changed.length && !diff.fw_changes.length;
  return (
    <div className="card" data-testid="abcl-diff">
      <h2 className="card-title">
        Changes {sideLabel(diff.from)} → {sideLabel(diff.to)}
      </h2>
      {empty && <p className="text-sm text-muted">No differences.</p>}
      <ItemList title="Added" items={diff.added} />
      <ItemList title="Removed" items={diff.removed} />
      {diff.fw_changes.length > 0 && (
        <section className="mb-3">
          <h3 className="section-title">Firmware</h3>
          <ul className="text-sm">
            {diff.fw_changes.map((f) => (
              <li key={f.unit_id}>
                <span className="font-mono">{f.serial ?? f.unit_id}</span>:{" "}
                {f.from.fw_version ?? "—"} → {f.to.fw_version ?? "—"}
              </li>
            ))}
          </ul>
        </section>
      )}
      {diff.changed.length > 0 && (
        <section>
          <h3 className="section-title">Changed</h3>
          <table className="table">
            <thead>
              <tr>
                <th>Serial</th>
                <th>Field</th>
                <th>Before</th>
                <th>After</th>
              </tr>
            </thead>
            <tbody>
              {diff.changed.flatMap((c) =>
                Object.entries(c.changes).map(([field, change]) => (
                  <tr key={`${c.unit_id}:${field}`}>
                    <td className="font-mono">{c.serial ?? c.unit_id}</td>
                    <td>{field}</td>
                    <td>{show(change.from)}</td>
                    <td>{show(change.to)}</td>
                  </tr>
                )),
              )}
            </tbody>
          </table>
        </section>
      )}
    </div>
  );
}
