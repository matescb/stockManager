/**
 * Client-side shapes for `/api/units` and `/api/places` (ADR-0038).
 *
 * Mirrors `backend/app/api/routes/units.py::serialize_unit` / `_detail` /
 * `serialize_event` and `places.py::_place_dict`; the enumerations mirror
 * `backend/app/domain/units/models.py`. A backend change to either has to
 * be reflected here.
 */

export const UNIT_STATES = [
  "received",
  "assembled",
  "flashed",
  "tested",
  "installed",
  "deployed",
  "returned",
  "repair",
  "scrapped",
] as const;
export type UnitState = (typeof UNIT_STATES)[number];

export const UNIT_KINDS = ["board", "device", "module", "sim", "other"] as const;
export type UnitKind = (typeof UNIT_KINDS)[number];

export const PLACE_KINDS = ["customer", "site", "repair", "other"] as const;
export type PlaceKind = (typeof PLACE_KINDS)[number];

export const IDENTIFIER_KINDS = [
  "mcu_uid",
  "imei",
  "iccid",
  "imsi",
  "msisdn",
  "mac",
  "eui64",
  "vendor_serial",
  "other",
] as const;
export type IdentifierKind = (typeof IDENTIFIER_KINDS)[number];

export const IDENTIFIER_LABELS: Record<IdentifierKind, string> = {
  mcu_uid: "MCU unique id",
  imei: "IMEI",
  iccid: "ICCID",
  imsi: "IMSI",
  msisdn: "MSISDN",
  mac: "MAC",
  eui64: "EUI-64",
  vendor_serial: "Vendor serial",
  other: "Other",
};

export type UnitEventKind =
  | "created"
  | "state_changed"
  | "fw_flashed"
  | "test_result"
  | "modification"
  | "moved"
  | "installed"
  | "removed"
  | "identifier_added"
  | "secret_added"
  | "note";

export const EVENT_LABELS: Record<UnitEventKind, string> = {
  created: "Created",
  state_changed: "State changed",
  fw_flashed: "Firmware flashed",
  test_result: "Test result",
  modification: "Modification",
  moved: "Moved",
  installed: "Installed",
  removed: "Removed",
  identifier_added: "Identifier added",
  secret_added: "Secret added",
  note: "Note",
};

/** Pill colouring per state. Uses the existing `pill` utility + tokens. */
export const STATE_PILL: Record<UnitState, string> = {
  received: "bg-panel2 text-muted",
  assembled: "bg-panel2 text-text",
  flashed: "bg-accent/15 text-accent",
  tested: "bg-success/20 text-success",
  installed: "bg-success/20 text-success",
  deployed: "bg-accent/20 text-accent",
  returned: "bg-warning/20 text-warning",
  repair: "bg-warning/20 text-warning",
  scrapped: "bg-danger/20 text-danger",
};

export type Unit = {
  id: string;
  code: string | null;
  part_id: string | null;
  kind: UnitKind;
  hw_revision: string | null;
  state: UnitState;
  source_lot_id: string | null;
  source_order_entry_id: string | null;
  source_build_id: string | null;
  storage_location_id: string | null;
  place_id: string | null;
  parent_unit_id: string | null;
  fw_version: string | null;
  fw_image_sha256: string | null;
  note: string | null;
  archived_at: string | null;
  created_at: string | null;
};

export type UnitIdentifier = { id: string; kind: IdentifierKind; value: string };

export type EffectiveWhereabouts = {
  storage_location_id: string | null;
  place_id: string | null;
  via_parent_unit_ids: string[];
};

export type UnitDetail = Unit & {
  identifiers: UnitIdentifier[];
  children: Unit[];
  effective_whereabouts: EffectiveWhereabouts;
};

export type UnitEvent = {
  id: string;
  seq: number;
  unit_id: string;
  kind: UnitEventKind;
  payload: Record<string, unknown>;
  occurred_at: string;
  recorded_at: string;
  actor_user_id: string | null;
  actor_token_id: string | null;
  station: string | null;
  idempotency_key: string | null;
  stock_entry_id: string | null;
};

export type EventPostResult = { event: UnitEvent; replayed: boolean };

export type Place = {
  id: string;
  name: string;
  kind: PlaceKind;
  parent_place_id: string | null;
  note: string | null;
  archived_at: string | null;
};

export type UnitFilters = {
  state?: UnitState | "";
  kind?: UnitKind | "";
  part_id?: string;
  place_id?: string;
  storage_location_id?: string;
  parent_unit_id?: string;
  q?: string;
};

/** `?state=…&kind=…` for the list endpoint; empty values are dropped. */
export function unitListQuery(filters: UnitFilters): string {
  const params = new URLSearchParams();
  for (const [key, value] of Object.entries(filters)) {
    if (typeof value === "string" && value.trim() !== "") params.set(key, value.trim());
  }
  params.set("limit", "1000");
  return params.toString();
}
