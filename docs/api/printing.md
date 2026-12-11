# Printing API

Audience: engineer

`/api/printing` — the loaded-roll setting, batch printing of code lists, and
the DataMatrix readability sample row. Template CRUD and test-print are
[label-templates](label-templates.md); the printing domain is
[domain/labels](../domain/labels.md).

Router: `backend/app/api/routes/printing.py`. Service:
`backend/app/domain/printing/label_batch.py`.

## Conventions

- `{ data, status }` envelope, as everywhere ([ARCHITECTURE.md](../ARCHITECTURE.md)).
- Reads are member-gated at the mount; every mutation is **admin+** via a
  route-level `require_role("admin")` (no route here names a resource in its
  path, so the BE2-009 oracle does not apply).
- There is ONE physical printer and signup is open, so admin+ is not enough:
  every route that queues or sends a print job (these two POSTs, template
  `test-print`, and the blank-batch prints in [codes](codes.md)) answers
  `403 printing.not_enabled` unless the workspace is listed in
  `PRINT_WORKSPACE_IDS` (comma-separated ids, `*` = all, empty = none — the
  default). `print-dispatch` ships only listed workspaces' jobs
  (`print_service.printing_allowed`).
- A workspace may have at most 1000 rows waiting (`queued`, held included);
  a request that would pass that is `409 printing.queue_full`
  (`label_batch.MAX_QUEUED_ROWS_PER_WORKSPACE`). An idempotent replay adds
  no rows.
- The two POSTs only **queue**: one `print_jobs` row per *row* of labels,
  `kind=batch_blank`, the rendered JScript in `payload`, the template's media
  key in `media`. The `print-dispatch` cron job ships them
  (`backend/app/cli/run_job.py`). They answer `202`.

Blank sticker batches print through the same path from
[`POST /api/codes/blank` (`print: true`) and `POST /api/codes/blank/{batch_id}/print`](codes.md#post-apicodesblank),
which pick the roll template by label kind.

## Media keys

A roll is identified by `"{width}x{height}x{columns}"` in millimetres —
`"10x5x6"` for the six-across PCB labels, `"25x25x1"` for bag stickers
(`backend/app/domain/printing/media.py::media_key`). Every template exposes its
key as `media` (`GET /api/label-templates/{id}`); every job rendered from one
carries it in `print_jobs.media`.

The printer holds ONE roll. `PUT /media` records which. A job whose media is
not the loaded roll stays `queued` with `error = "waiting for media 10x5x6"`
and goes out on the first dispatch pass after the setting matches. No setting
(`null`) means every job prints — the behaviour before migration `0098`. A job
with no media (written before `0098`) is never held.

## Routes

### `GET /api/printing/media`

```json
{ "loaded": { "width_mm": 10.0, "height_mm": 5.0, "columns": 6, "key": "10x5x6" },
  "queue":  [ { "media": "25x25x1", "queued": 3, "held": true } ] }
```

`queue` counts this workspace's queued jobs that carry a payload (i.e. are
waiting for the dispatcher), grouped by media. `held: true` = not the loaded
roll.

### `PUT /api/printing/media`

Admin+. Body `{ "media": { "width_mm", "height_mm", "columns" } }` or
`{ "media": null }` to clear. `width_mm`/`height_mm` in `(0, 500]`, `columns`
1–12. Returns the same shape as `GET`. Audit `printing.media_changed`
(`media=… previous=…`), written only when the value changes.

### `POST /api/printing/print-codes`

Admin+, 20/min per workspace. Body:

| Field | Notes |
|---|---|
| `template_id` | A template of this workspace; foreign or unknown → `404`. |
| `codes` | 1–600 codes. Each is normalised like a scan (`codes.service.normalize_code`: upper-case, `-`/spaces dropped, `O→0`, `I/L→1`) and must then be 1–16 Crockford characters. A duplicate after normalising is a `400`. |
| `idempotency_key` | 1–120 chars. Row `i` is keyed `{key}:row{i}`; a retry returns the jobs already queued. |

Codes are **not** looked up: a pre-printed sticker carries a code that has no
object yet. Each label's context is `template_service.code_context` — `code`,
`code_head`, `code_tail`, `url`, `workspace`; object fields render empty.

`202` → `{ "rows": 2, "jobs": [ { "id", "status": "queued", "media": "10x5x6", "error": null } ] }`.
`error` is the held reason when another roll is loaded.

`400 label_template.invalid` for a bad code list, or a template that cannot
render one of the codes (e.g. a DataMatrix pinned to 12x12 — see below).
Audit `label.codes_queued` (`codes=… rows=… media=…`), only when a job was
created.

### `POST /api/printing/sample-sheet`

Admin+, 10/min per workspace. Body (all optional): `template_id` (default: this
workspace's `Board label 10x5, 6 across`; `404` when it has not been seeded),
`code` (default `SAMPLE00`, normalised like `print-codes`), `idempotency_key`
(default: fresh, so each call queues a new row).

Queues ONE row — six labels, each the same code in a different DataMatrix
variant, captioned with the variant name
(`backend/app/domain/printing/sample_sheet.py`):

| Column | Variant | Notes |
|---|---|---|
| 1 | `auto` | square, printer picks the size |
| 2 | `12x12` | cannot hold an 8-char code (5 codewords); printed as the caption `12x12 n/a`, no symbol |
| 3 | `14x14` | the board-label default, 6-dot (0.254 mm) modules |
| 4 | `16x16` | same module, one size up |
| 5 | `8x32` | rectangular; caption underneath |
| 6 | `14x14L` | 14x14 with 7-dot (0.296 mm) modules |

Audit `label.sample_queued`.

## DataMatrix sizing

The `datamatrix` element ([label-templates](label-templates.md#elements))
may pin `rows` + `cols` to an ECC 200 size. With a pinned size the cab prints
exactly that symbol, and a payload too long for it is status error `B` — the
whole row is dropped. The renderer refuses first
(`backend/app/domain/printing/datamatrix.py::options`), using a conservative
codeword estimate: an 8-character Crockford code needs 6–8 codewords, so
`12x12` (5) never fits one and `14x14` (8) always does. An unknown size, or
`rows` without `cols`, is refused on template write (`400`).

## Don't

- **Don't ship a held job by hand.** Switch the roll (`PUT /media`); the next
  `print-dispatch` pass ships it and clears the reason.
- **Don't print bag/board batches synchronously.** Queue them; a 100-row batch
  on the request path would hold the single uvicorn worker.
- **Don't use the cab's `S …,dx,col` multi-column form.** It repeats one label
  format across the row — every column would carry the same code. Rows are
  one wide label (`label_render.row_geometry`).

## See also

- [label-templates](label-templates.md) — CRUD, elements, bindings, test-print
- [codes](codes.md) — the codes the labels carry
- [domain/labels](../domain/labels.md) — pipeline, job ledger, injection guard
- [runbooks/label-printer](../runbooks/label-printer.md) — bring-up, switching rolls, stuck jobs
