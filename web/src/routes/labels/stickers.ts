/**
 * Data layer for pre-printed blank stickers and the printer's loaded roll.
 *
 * REST surface:
 *
 *   POST /codes/blank                    mint a batch; `print: true` queues it (admin)
 *   GET  /codes/blank/batches            batches with printed / assigned counts
 *   POST /codes/blank/{batch_id}/print   re-print a batch (admin)
 *   GET  /printing/media                 loaded roll + queued jobs per media
 *   PUT  /printing/media                 set / clear the loaded roll (admin)
 *   POST /printing/sample-sheet          one row of DataMatrix variants (admin)
 *
 * Printing only QUEUES: the `print-dispatch` cron job ships rows, and holds
 * every row rendered for a roll that is not loaded ("waiting for media …").
 */
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { z } from "zod";
import { api, ApiError } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import { useApiMutation } from "@/lib/mutations";
import { useWsKey, wsKeyOf } from "@/lib/queryKeys";
import { LABEL_TEMPLATES_KEY } from "./data";

export const STICKERS_KEY = "blank-stickers";
export const MEDIA_KEY = "printing-media";

export type StickerKind = "bag" | "board";

/** One roll the owner loads. `key` is the server's media key. */
export type Roll = {
  kind: StickerKind;
  label: string;
  width_mm: number;
  height_mm: number;
  columns: number;
  key: string;
};

export const ROLLS: readonly Roll[] = [
  { kind: "bag", label: "Bag stickers 25 x 25 mm", width_mm: 25, height_mm: 25, columns: 1, key: "25x25x1" },
  { kind: "board", label: "Board labels 10 x 5 mm, 6 across", width_mm: 10, height_mm: 5, columns: 6, key: "10x5x6" },
];

export function rollForKind(kind: StickerKind): Roll {
  return ROLLS.find((r) => r.kind === kind) ?? ROLLS[0];
}

/** Human name of a media key; unknown keys read as themselves. */
export function mediaLabel(key: string | null | undefined): string {
  if (!key) return "any roll";
  return ROLLS.find((r) => r.key === key)?.label ?? key;
}

/** How many printer rows `count` labels take on `kind`'s roll. */
export function rowsFor(kind: StickerKind, count: number): number {
  const columns = rollForKind(kind).columns;
  return count > 0 ? Math.ceil(count / columns) : 0;
}

export const QueuedJobSchema = z.object({
  id: z.string(),
  status: z.string(),
  media: z.string().nullish(),
  error: z.string().nullish(),
});

export const QueuedSchema = z.object({
  rows: z.number(),
  jobs: z.array(QueuedJobSchema),
});
export type Queued = z.infer<typeof QueuedSchema>;

/** The "waiting for media …" reason of a queued batch, if any row is held. */
export function heldReason(queued: Queued | null | undefined): string | null {
  return queued?.jobs.find((j) => j.error?.startsWith("waiting for media"))?.error ?? null;
}

export const BatchSchema = z.object({
  batch_id: z.string(),
  label_kind: z.string().nullish(),
  total: z.number(),
  assigned: z.number(),
  printed: z.number(),
  created_at: z.string(),
  last_printed_at: z.string().nullish(),
});
export type Batch = z.infer<typeof BatchSchema>;

const MintedSchema = z.object({
  batch_id: z.string(),
  label_kind: z.string(),
  codes: z.array(z.object({ code: z.string() }).passthrough()),
  print: QueuedSchema.nullish(),
});
export type Minted = z.infer<typeof MintedSchema>;

export const MediaStateSchema = z.object({
  loaded: z
    .object({
      width_mm: z.number(),
      height_mm: z.number(),
      columns: z.number(),
      key: z.string(),
    })
    .nullable(),
  queue: z.array(
    z.object({ media: z.string().nullable(), queued: z.number(), held: z.boolean() }),
  ),
});
export type MediaState = z.infer<typeof MediaStateSchema>;

export function useBlankBatches() {
  return useQuery({
    queryKey: useWsKey(STICKERS_KEY, "batches"),
    queryFn: ({ signal }) =>
      api.parsed.get("/codes/blank/batches", z.array(BatchSchema), { signal }),
  });
}

export function useMediaState() {
  return useQuery({
    queryKey: useWsKey(MEDIA_KEY),
    queryFn: ({ signal }) => api.parsed.get("/printing/media", MediaStateSchema, { signal }),
    // The dispatcher drains the queue every minute; keep the page honest.
    refetchInterval: 30_000,
  });
}

function useInvalidate() {
  const qc = useQueryClient();
  const { workspaceId } = useAuth();
  return () => {
    void qc.invalidateQueries({ queryKey: wsKeyOf(workspaceId, STICKERS_KEY) });
    void qc.invalidateQueries({ queryKey: wsKeyOf(workspaceId, MEDIA_KEY) });
    void qc.invalidateQueries({ queryKey: wsKeyOf(workspaceId, LABEL_TEMPLATES_KEY) });
  };
}

export function useMintAndPrint() {
  const invalidate = useInvalidate();
  return useApiMutation<Minted, { kind: StickerKind; count: number }>({
    mutationKey: [STICKERS_KEY, "mint"],
    mutationFn: ({ kind, count }) =>
      api.parsed.post("/codes/blank", MintedSchema, { count, label_kind: kind, print: true }),
    onSuccess: invalidate,
  });
}

export function useReprintBatch() {
  const invalidate = useInvalidate();
  return useApiMutation<Queued, { batchId: string; onlyUnassigned: boolean }>({
    mutationKey: [STICKERS_KEY, "reprint"],
    mutationFn: ({ batchId, onlyUnassigned }) =>
      api.parsed.post(`/codes/blank/${encodeURIComponent(batchId)}/print`, QueuedSchema, {
        only_unassigned: onlyUnassigned,
      }),
    onSuccess: invalidate,
  });
}

export function useSetLoadedRoll() {
  const invalidate = useInvalidate();
  return useApiMutation<MediaState, Roll | null>({
    mutationKey: [MEDIA_KEY, "put"],
    mutationFn: async (roll) =>
      MediaStateSchema.parse(
        await api.put("/printing/media", {
          media: roll
            ? { width_mm: roll.width_mm, height_mm: roll.height_mm, columns: roll.columns }
            : null,
        }),
      ),
    onSuccess: invalidate,
  });
}

/** The DataMatrix sample row on the board roll. The board template is seeded
 *  on first use, so a fresh workspace does not dead-end on a 404. */
export function useSampleSheet() {
  const invalidate = useInvalidate();
  return useApiMutation<Queued, void>({
    mutationKey: [MEDIA_KEY, "sample"],
    mutationFn: async () => {
      try {
        return await api.parsed.post("/printing/sample-sheet", QueuedSchema, {});
      } catch (err) {
        if (!(err instanceof ApiError) || err.status !== 404) throw err;
        await api.post("/label-templates/defaults", {});
        return api.parsed.post("/printing/sample-sheet", QueuedSchema, {});
      }
    },
    onSuccess: invalidate,
  });
}
