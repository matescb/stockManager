/**
 * The printable ABCL sheet — presentational only.
 *
 * A tree table: one row per unit, depth-first in server order, the name
 * indented by depth. Paper is the point (it goes in the box with the
 * device), so every row spells out serial, part, revision, firmware and
 * identifiers; modifications are listed under the part name.
 *
 * Secrets are never shown — the server sends only a count, and the sheet
 * prints that count.
 */
import type { ReactNode } from "react";
import { formatDate, formatDateTime } from "@/lib/format";
import { ABCL_NO_PRINT_CLASS, ABCL_PRINT_CSS, ABCL_ROOT_ATTR } from "./printStyles";
import type { Abcl, AbclItem } from "./types";

const INDENT_REM = 1.25;

function shortSha(sha: string | null): string {
  return sha ? sha.slice(0, 12) : "";
}

function partLabel(item: AbclItem): string {
  return item.part.name ?? "(part removed)";
}

function AbclRow({ item }: { item: AbclItem }) {
  return (
    <tr data-testid="abcl-row" data-depth={item.depth}>
      <td>
        <div style={{ paddingLeft: `${item.depth * INDENT_REM}rem` }}>
          <div className="font-medium">
            {item.depth > 0 && <span aria-hidden="true">└ </span>}
            {partLabel(item)}
          </div>
          {(item.part.mpn || item.part.manufacturer) && (
            <div className="text-xs text-muted">
              {[item.part.manufacturer, item.part.mpn].filter(Boolean).join(" · ")}
            </div>
          )}
          {item.modifications.length > 0 && (
            <ul className="text-xs mt-1 list-disc pl-4">
              {item.modifications.map((m, i) => (
                <li key={i}>
                  {formatDate(m.occurred_at)} — {m.text}
                  {m.by.name || m.by.station ? ` (${m.by.name ?? m.by.station})` : ""}
                </li>
              ))}
            </ul>
          )}
        </div>
      </td>
      <td className="abcl-mono font-mono">{item.serial ?? ""}</td>
      <td>{item.kind}</td>
      <td>{item.hw_revision ?? ""}</td>
      <td>
        {item.fw_version ?? ""}
        {item.fw_image_sha256 && (
          <div className="text-xs text-muted font-mono abcl-mono" title={item.fw_image_sha256}>
            {shortSha(item.fw_image_sha256)}
          </div>
        )}
      </td>
      <td className="text-xs">
        {item.identifiers.map((i) => (
          <div key={`${i.kind}:${i.value}`}>
            <span className="text-muted">{i.kind}</span> <span className="font-mono">{i.value}</span>
          </div>
        ))}
      </td>
      <td>{item.state}</td>
      <td className="text-xs">{item.installed_since ? formatDate(item.installed_since) : ""}</td>
      <td className="text-xs">{item.secrets_count > 0 ? item.secrets_count : ""}</td>
    </tr>
  );
}

export default function AbclSheet({
  data,
  title,
  controls,
}: {
  data: Abcl;
  /** Overrides the heading, e.g. "Snapshot v2". */
  title?: string;
  controls?: ReactNode;
}) {
  const { header, items } = data;
  const rootProps: Record<string, string> = { [ABCL_ROOT_ATTR]: "" };
  return (
    <div {...rootProps}>
      <style>{ABCL_PRINT_CSS}</style>
      {controls && <div className={ABCL_NO_PRINT_CLASS}>{controls}</div>}
      <div className="text-sm">
        <h1 className="page-title">
          {title ?? "As-built configuration"} — {header.part.name ?? header.kind}{" "}
          <span className="font-mono">{header.serial}</span>
        </h1>
        <div className="text-xs text-muted mb-3">
          {header.item_count} item{header.item_count === 1 ? "" : "s"} · generated{" "}
          {formatDateTime(header.generated_at)}
          {header.generated_by.name ? ` by ${header.generated_by.name}` : ""}
        </div>
        <table className="table">
          <thead>
            <tr>
              <th>Item</th>
              <th>Serial</th>
              <th>Kind</th>
              <th>HW rev</th>
              <th>Firmware</th>
              <th>Identifiers</th>
              <th>State</th>
              <th>Installed</th>
              <th title="Stored secrets (count only)">Secrets</th>
            </tr>
          </thead>
          <tbody>
            {items.map((item) => (
              <AbclRow key={item.unit_id} item={item} />
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}
