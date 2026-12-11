/**
 * Wire types for the as-built configuration list (ABCL) of a unit —
 * `GET /api/units/{id}/abcl`, its snapshots and its diff. The server
 * shape is built by `backend/app/domain/units/abcl.py`.
 */

export type AbclPart = {
  id: string | null;
  name: string | null;
  mpn: string | null;
  manufacturer: string | null;
};

export type AbclModification = {
  occurred_at: string | null;
  text: string;
  by: { user_id: string | null; name: string | null; token_id: string | null; station: string | null };
};

export type AbclItem = {
  unit_id: string;
  parent_unit_id: string | null;
  depth: number;
  serial: string | null;
  kind: string;
  part: AbclPart;
  hw_revision: string | null;
  state: string;
  fw_version: string | null;
  fw_image_sha256: string | null;
  identifiers: { kind: string; value: string }[];
  modifications: AbclModification[];
  installed_since: string | null;
  secrets_count: number;
};

export type AbclHeader = {
  unit_id: string;
  serial: string | null;
  kind: string;
  part: AbclPart;
  generated_at: string;
  generated_by: { user_id: string | null; name: string | null };
  item_count: number;
};

export type Abcl = { header: AbclHeader; items: AbclItem[] };

export type AbclSnapshotSummary = {
  id: string;
  unit_id: string;
  version: number;
  reason: string | null;
  created_at: string;
  created_by: string | null;
  item_count: number;
};

export type AbclSnapshot = AbclSnapshotSummary & { content: Abcl };

export type AbclItemSummary = {
  unit_id: string;
  serial: string | null;
  kind: string | null;
  part_name: string | null;
  parent_unit_id: string | null;
  depth: number | null;
};

export type AbclSide = {
  live: boolean;
  version: number | null;
  created_at?: string;
  reason?: string | null;
};

export type AbclDiffResult = {
  from: AbclSide;
  to: AbclSide;
  added: AbclItemSummary[];
  removed: AbclItemSummary[];
  changed: { unit_id: string; serial: string | null; changes: Record<string, { from: unknown; to: unknown }> }[];
  fw_changes: {
    unit_id: string;
    serial: string | null;
    from: { fw_version: string | null; fw_image_sha256: string | null };
    to: { fw_version: string | null; fw_image_sha256: string | null };
  }[];
};

/** "live" or a snapshot version. */
export type AbclRef = "live" | number;
