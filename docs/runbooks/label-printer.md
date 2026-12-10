# Runbook: label printer — bring-up, switching rolls, stuck jobs

Audience: engineer / on-call

- **When to run**: first enabling printing in prod; the owner swaps the roll
  in the cab SQUIX; print jobs sit in `queued` or end in `failed`.
- **Severity**: routine (bring-up, roll swap) / SEV-3 (printing broken — no
  stock data is affected; a failed print registers nothing)
- **Time-to-recovery target**: 30 minutes
- **Owner**: repo owner

The printer is a cab SQUIX 4/600 on the warehouse LAN, shared with skladVA and
reached through skladVA's reverse-SSH tunnel plus a stockManager-specific
socat bridge. Architecture and the one-time setup live in
[deployment.md — Label printer connectivity](../deployment.md#label-printer-connectivity);
this page is the operational side. **`PRINT_HOST` empty means printing is
disabled, and that is the shipped default** (CLAUDE.md).

## Pre-flight

- SSH to the VPS as an admin; `sudo -u deploy docker compose …` works from
  `/srv/stockmanager`.
- An admin login on the app (the media setting and batch routes are admin+).
- Know which roll is physically loaded: `25x25x1` (bag stickers) or `10x5x6`
  (PCB labels, six across). A different roll: `{width}x{height}x{columns}` in mm.

## Steps

### A. First bring-up

1. Do steps 1–6 of
   [deployment.md — Label printer connectivity](../deployment.md#label-printer-connectivity)
   (tunnel check, gateway/subnet, `deploy/systemd/stockmanager-printer-bridge.service`,
   ufw rule, `PRINT_HOST`/`PRINT_PORT`, in-container `ESC s` check).
2. Seed the templates: `POST /api/label-templates/defaults` (or the Labels
   page). This adds `Bag sticker 25x25` and `Board label 10x5, 6 across`.
3. Measure a roll and correct the template geometry with
   `PATCH /api/label-templates/{id}`: `gap_mm` (feed gap), `column_pitch_mm`
   (left edge to left edge across), `edge_margin_mm` (liner edge to the first
   label). The seeded values are guesses.
4. Set the loaded roll: `PUT /api/printing/media`
   `{"media": {"width_mm": 10, "height_mm": 5, "columns": 6}}`.
5. Print the readability row: `POST /api/printing/sample-sheet` with `{}`.
   It is queued; `print-dispatch` ships it within a minute. Scan every column
   with the USB hand scanner and the phone; columns are, left to right,
   `auto`, `12x12 n/a`, `14x14`, `16x16`, `8x32`, `14x14L`
   ([api/printing](../api/printing.md#post-apiprintingsample-sheet)). Keep
   the smallest variant both readers decode first time, and set it on the
   board template's `datamatrix` element.

### B. Switching rolls

1. Swap the roll in the printer and let it calibrate (feed one label).
2. `PUT /api/printing/media` with the new roll. Jobs that were waiting for
   it go out on the next `print-dispatch` pass (≤ 60 s); jobs for the old roll
   now wait with `waiting for media …`.
3. `GET /api/printing/media` — `queue` lists what is waiting per roll.

skladVA does not read this setting. If skladVA prints while the PCB roll is
loaded, it prints onto it — coordinate roll swaps with skladVA's operator.

### C. Jobs stuck in `queued`

1. `GET /api/printing/media`. A row with `held: true` is waiting for a roll
   that is not loaded — expected; load it (B) or leave it.
2. `held: false` but not shipping: is printing enabled?
   ```bash
   sudo -u deploy docker compose -f docker-compose.prod.yml --env-file .env.prod \
       exec backend python -c "from app.core.config import settings; print(repr(settings().PRINT_HOST))"
   ```
   `''` = disabled by configuration; `print-dispatch` is a no-op by design.
3. Is the dispatcher running?
   `sudo -u deploy docker compose -f docker-compose.prod.yml --env-file .env.prod logs --tail 50 backend-cron-printing`

### D. Jobs ending in `failed`

`print_jobs.error` carries the driver's reason. `printer … rejected or failed
the job: … B` is a protocol / barcode-data error (a template the printer
cannot draw); `E` is a synchronisation error (declared `S` geometry does not
match the loaded media — check `gap_mm` and that the media setting matches the
roll); a connection error means the tunnel or the bridge is down —
`systemctl status stockmanager-printer-bridge` on the VPS and
`systemctl status skladva-printer-tunnel` on the warehouse host. The printer
accepts one connection at a time, so a stockManager batch and a skladVA print
racing each other can fail one side; re-queue with a fresh idempotency key.

## Verification

- In-container `ESC s` returns `Y-000000N` (online, idle).
- `GET /api/printing/media` shows the roll you loaded and no unexpected
  `held: false` backlog after a dispatch pass.
- The sample row (A.5) comes out with six labels, each in its own column.

## Rollback

- Disable printing: `PRINT_HOST=` in `.env.prod`, then
  `up -d backend backend-cron-printing`. Queued jobs stay queued.
- Stop the bridge: `systemctl disable --now stockmanager-printer-bridge`.
- Clear the media setting: `PUT /api/printing/media` `{"media": null}` —
  every queued job becomes eligible again, so only do this with the right
  roll loaded or printing disabled.

## Post-mortem prompts

- Was the trigger clear?
- Did this runbook match reality?
- What edit would have helped?
