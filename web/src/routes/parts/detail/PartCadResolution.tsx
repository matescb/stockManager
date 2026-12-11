/**
 * "Where KiCad gets it from" — the part's symbol and footprint as the
 * KiCad HTTP library resolves them, read off `GET /api/parts/{id}/eda`
 * (`symbol_source`, `symbol_ref_resolved`, `footprint_source`,
 * `footprint_ref_resolved`, `package_code`; ADR-0037).
 *
 * The form below this card says what is SET on the part; this card says
 * what KiCad actually GETS, which differs whenever the part inherits:
 * "Inherited from category: C (canonical)", "From package 0402:
 * C_0402_1005Metric (canonical)". Nothing here resolves anything — the
 * server's answer is the only derivation (`kicad_library.part_references`).
 *
 * The record names the resolved entry only by its ref
 * (`PCM_SM_<slug>:<name>`), so the hosted row behind an inherited slot is
 * found by its entry name in the library list; the part's own slot uses
 * its id. A name the list does not hold still renders, without a source.
 */
import type { EdaFootprint, EdaSymbol, PartEda } from "@/types";

type SlotKind = "symbol" | "footprint";
type Entry = Pick<EdaSymbol | EdaFootprint, "id" | "name" | "source" | "archived_at">;

export type SlotDescription = {
  /** One line: how the slot resolves and to what. */
  summary: string;
  /** The exact ref KiCad receives, or null when nothing resolves. */
  ref: string | null;
};

/** The `Entry` half of a `LibNick:Entry` ref. */
function entryName(ref: string): string {
  const colon = ref.indexOf(":");
  return colon === -1 ? ref : ref.slice(colon + 1);
}

function hostedLabel(
  ref: string | null,
  ownId: string | null,
  entries: readonly Entry[],
  useOwnId: boolean,
): string {
  const name = ref ? entryName(ref) : "";
  const row = useOwnId && ownId
    ? entries.find((e) => e.id === ownId)
    : entries.find((e) => e.name === name && e.archived_at === null);
  if (!row) return name || "(unnamed)";
  return `${row.name} (${row.source})`;
}

export function describeSlot({
  kind,
  source,
  ref,
  packageCode,
  ownId,
  entries,
}: {
  kind: SlotKind;
  source: string;
  ref: string | null;
  packageCode: string | null;
  ownId: string | null;
  entries: readonly Entry[];
}): SlotDescription {
  switch (source) {
    case "part":
      return {
        summary: `Set on this part: ${hostedLabel(ref, ownId, entries, true)}`,
        ref,
      };
    case "part_external":
      return {
        summary: `Set on this part (your local KiCad library): ${ref ?? ""}`,
        ref,
      };
    case "category":
      return {
        summary: `Inherited from category: ${hostedLabel(ref, null, entries, false)}`,
        ref,
      };
    case "package_map":
      return {
        summary: `From package ${packageCode ?? "?"}: ${hostedLabel(ref, null, entries, false)}`,
        ref,
      };
    case "category_text":
      return {
        summary: `Inherited from category (text default): ${ref ?? ""}`,
        ref,
      };
    case "none":
      return { summary: `None: KiCad gets no ${kind} for this part`, ref: null };
    default:
      // A source this build does not know yet: say what the server said.
      return { summary: `${source}: ${ref ?? "—"}`, ref };
  }
}

const HEADING_ID = "cad-resolution-title";

export function PartCadResolution({
  config,
  symbols,
  footprints,
}: {
  config: PartEda | null;
  symbols: readonly Entry[];
  footprints: readonly Entry[];
}) {
  if (config === null) {
    return (
      <section className="card p-4 space-y-1" aria-labelledby={HEADING_ID}>
        <h3 id={HEADING_ID} className="card-title">Where KiCad gets it from</h3>
        <p className="text-sm text-muted">
          This part has no CAD configuration yet, so the server does not report
          where its symbol and footprint come from. KiCad still gives it what
          its category supplies; saving this tab once shows the source here.
        </p>
      </section>
    );
  }
  // An older server does not send the resolution fields at all.
  if (config.symbol_source === undefined && config.footprint_source === undefined) {
    return null;
  }

  const slots: Array<{ title: string; slot: SlotDescription }> = [
    {
      title: "Symbol",
      slot: describeSlot({
        kind: "symbol",
        source: config.symbol_source ?? "none",
        ref: config.symbol_ref_resolved ?? null,
        packageCode: null,
        ownId: config.symbol_id,
        entries: symbols,
      }),
    },
    {
      title: "Footprint",
      slot: describeSlot({
        kind: "footprint",
        source: config.footprint_source ?? "none",
        ref: config.footprint_ref_resolved ?? null,
        packageCode: config.package_code ?? null,
        ownId: config.footprint_id,
        entries: footprints,
      }),
    },
  ];

  return (
    <section className="card p-4 space-y-2" aria-labelledby={HEADING_ID}>
      <h3 id={HEADING_ID} className="card-title">Where KiCad gets it from</h3>
      <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-2 text-sm">
        {slots.map(({ title, slot }) => (
          <div key={title} className="contents">
            <dt className="label mb-0">{title}</dt>
            <dd>
              <div>{slot.summary}</div>
              {/* The ref line, unless the summary already ends with it. */}
              {slot.ref && !slot.summary.endsWith(slot.ref) && (
                <div className="font-mono text-xs text-muted">{slot.ref}</div>
              )}
            </dd>
          </div>
        ))}
      </dl>
      <p className="text-xs text-muted">
        A part in a parametric category inherits both: change them on the
        category (Settings → Categories → CAD), not here.
      </p>
    </section>
  );
}
