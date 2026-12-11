# Parametric CAD rollout runbook

Audience: engineer

The order and procedure for moving an existing workspace onto the parametric
CAD model (ADR-0037): leaf categories, one canonical symbol per passive class,
one canonical footprint per package and class, and names without project
roles. Eight operator-run jobs, each a dry run → CSV to the owner → `pg_dump`
→ `--apply`. Job reference: [deployment.md → Operator-run jobs](../deployment.md#operator-run-jobs).
What "parametric" means and what the write paths enforce from now on:
[rulebook/adding-parts.md](../rulebook/adding-parts.md).

## When

Once per workspace, after the release that ships the jobs is deployed. Merging
that release changes no data: every step below is an explicit operator run.
Re-running a step later is safe — every job is idempotent, so a second dry run
of a finished step reports nothing to do.

Not an incident procedure. It rewrites categories, CAD links and part names on
a system with no staging environment, so it is a planned change with an owner
review between every dry run and its apply.

## Severity

Routine. A step becomes SEV-3 only if an `--apply` produced something the
reviewed CSV did not show; stop the sequence and go to that step's rollback.

## TTR

Half a day for the whole sequence, almost all of it the owner reading CSVs.
Each job runs in seconds to a minute at prod's scale.

## Pre-flight

- `spec-normalize` has been run to completion once (its own
  [runbook](spec-normalize.md)). `category-seed` installs value templates that
  read canonical spec keys, and a part that has not been normalised renders a
  half Value (deployment.md → "Order matters for `category-seed --apply`").
- Nobody is mid-import or editing CAD. Every job re-checks each row against
  the state its report was built from and reports a changed row as `skipped`,
  but a CSV the owner approved is stale for that part.
- Every job is dry run by default and writes nothing without `--apply`
  (`backend/app/cli/run_job.py`, a dry run ends in ROLLBACK). Six of them
  refuse `--apply` without `--report`: `category-refine`, `symbol-collapse`,
  `footprint-collapse`, `footprint-dedupe`, `part-rename` and `spec-normalize` (`requires_report=True` in
  `backend/app/cli/run_job_operator.py:401-472` and `backend/app/cli/run_job.py`).
  Pass `--report` on every apply anyway: the CSV is the rollback input for all
  of them.
- Scope with `--workspace <uuid>` on both the dry run and the apply if more
  than one workspace exists; the owner reviews one workspace at a time.

## The per-step procedure

Every step below is the same four moves; only the job name and flags change.
`<job>` and `<flags>` are the step's.

1. **Dry run**, to a file inside the container:

   ```bash
   cd /srv/stockmanager
   sudo -u deploy docker compose -f docker-compose.prod.yml --env-file .env.prod \
       exec backend python -m app.cli.run_job <job> <flags> \
       --dry-run --workspace <uuid> --report /tmp/<job>.csv
   ```

2. **Copy the CSV out and send it to the owner.** The file is written `0600`;
   `/tmp` in the container goes away with the next deploy.

   ```bash
   sudo -u deploy docker compose -f docker-compose.prod.yml --env-file .env.prod \
       exec -T backend cat /tmp/<job>.csv > ~/<job>.csv
   ```

   Do not apply until the owner has answered. The things to read are listed
   per step.

3. **Take a `pg_dump`** — see [backup-restore](backup-restore.md). One dump
   per step, named after the step, so a rollback restores to just before it.

4. **Apply** with the same flags and scope, keeping the applied CSV:

   ```bash
   sudo -u deploy docker compose -f docker-compose.prod.yml --env-file .env.prod \
       exec backend python -m app.cli.run_job <job> <flags> \
       --apply --workspace <uuid> --report /tmp/<job>-applied.csv
   sudo -u deploy docker compose -f docker-compose.prod.yml --env-file .env.prod \
       exec -T backend cat /tmp/<job>-applied.csv > ~/<job>-applied.csv
   ```

   Then re-run the dry run: it must report nothing left to do (or only the
   rows it deliberately leaves alone: `stayed`, `kept`, `flagged`, `review`).

A rollback that goes through `PUT /api/parts/{id}/eda` replaces the part's
whole CAD configuration: read it with `GET` first and send back every other
field, plus `override_reason` because the category now governs the slot.

If a step's rollback below does not describe what went wrong, restore that
step's `pg_dump` with [backup-restore](backup-restore.md). A restore is the
right answer whenever more than a handful of rows are involved.

## Steps

### 1. `category-seed`

Creates the missing seed categories (passive roots with their leaves, ICs,
Connectors, …) and fills KiCad metadata where it is NULL
(`backend/app/domain/categories/seed.py`). No flags.

- **Owner reads:** `skipped` rows (a name collision is a rename for a human).
- **Rollback:** it never overwrites or deletes. Archive the categories the
  `created` rows name (`category_id` column of the applied CSV); a filled
  column goes back to NULL on the categories listed in the
  `category.seed` audit row's `target_ids`.

### 2. `cad-wire`

First, on the owner's PC, `scripts/cad_canonical_seed.py --apply` uploads the
canonical KiCad entries (`source=canonical`). Then `cad-wire` sets each wired
category's `default_symbol_id` where it is NULL and creates the package-map
rows it is missing, per class
(`backend/app/domain/categories/cad_wire.py:251`). Flag: `--adopt-name-held`
(only after the owner has judged the `name_held` rows).

- **Owner reads:** `name_held` (a canonical name held by a vendor import or
  hand upload — adopt it, or archive it and re-run the seed script), `kept`
  (a category already points elsewhere), `missing` (the seed script has not
  uploaded that entry).
- **Rollback:** for each `set` row, `kind=symbol`: set the category's
  `default_symbol_id` back to NULL (`PATCH /api/categories/{id}` with
  `default_symbol_id: null`); `kind=footprint`: remove the map row with
  `DELETE /api/categories/{id}/package-footprints/{package}`
  (`backend/app/api/routes/category_cad.py`). It only filled NULLs and created
  rows, so nothing else needs restoring. Audit: `category.cad_wired`.

### 3. `category-refine`

Moves parts filed directly under a seed root (Capacitors, Diodes, Inductors,
Transistors) into the leaf their description and specs agree on
(`backend/app/domain/categories/refine.py:325`). `--apply` requires
`--report`.

- **Owner reads:** `would_move` rows (`before` → `after`, `rule`), `stayed`
  rows with their reason (ambiguous evidence is for a human to file), and the
  trailing `no_package` gap list: parametric-class parts with no `package`
  spec, which steps 6 and the footprint map cannot serve until it is filled.
- **Rollback:** set each `moved` part's `category_id` back to the category at
  the `before` path (`PATCH /api/parts/{id}`). Audit: one
  `part.category_refined` row per moved part.

### 4. `spec-normalize` (again)

The parts step 3 moved now sit under a leaf whose spec schema may differ from
the root's; normalise once more so their canonical keys match. Procedure and
rollback: [spec-normalize runbook](spec-normalize.md).

### 5. `symbol-collapse`

Clears per-part symbols that the category's default replaces: vendor symbols
under a text default, and plain passive symbols whose pins match a hosted
default (polarised never mixed with non-polarised)
(`backend/app/domain/eda/symbol_collapse.py:516`). Flag: `--archive-orphans`
(archives, never deletes, symbols nothing references any more). `--apply`
requires `--report`.

- **Owner reads:** `would_clear` rows by `rule`, `kept` rows with their
  `detail` (refused by the pin check), and `rule=orphan` rows when
  `--archive-orphans` is passed.
- **Rollback:** for each `cleared` row, put `symbol_id` back on the part
  (`PUT /api/parts/{id}/eda` with `symbol_id` and an `override_reason`, since
  the category now governs the slot). Each `archived` orphan comes back with
  `POST /api/eda/symbols/{id}/restore` (`backend/app/api/routes/eda.py`).
  Audit: `eda.symbol_collapse`, `eda_symbol.archived`.

### 6. `footprint-collapse`

Clears a part's own footprint where its `package` resolves through the
category map and the pads agree within tolerance
(`backend/app/domain/eda/footprint_collapse.py:467`). Flags: `--tolerance-mm`
(default 0.15), `--trust-stock-names` (clear an external stock ref whose name
matches the mapped footprint). `--apply` requires `--report`.

- **Owner reads:** `flagged` rows (pad count/number differences, deltas over
  tolerance, external refs), and `stale_model_placements` /
  `stale_pin_pad_acceptances` on the `would_clear` rows.
- **Rollback:** for each `cleared` row, restore the old footprint with
  `PUT /api/parts/{id}/eda` plus `override_reason`: `old_kind=hosted` →
  `footprint_id = old_footprint_id`; `old_kind=external` →
  `footprint_ref_external = old_footprint`. Audit: `eda.footprint_collapse`.

### 7. `footprint-dedupe`, then `footprint-dedupe --symbols`

Groups hosted footprints (then symbols) whose geometry signature, 3D model
and class are all equal, repoints every reference to the group's keeper and
archives the rest (`backend/app/domain/eda/footprint_dedupe.py`). A
capacitor and a resistor entry are never one group, two `canonical` entries
are never one group (`C` / `C_Polarized`, `D` / `D_Zener` stay apart; the
symbol signature also reads the drawing), and a polarised two-pad land
pattern is only listed, never merged. Run the footprint pass, review,
apply (`--report` is required); then the `--symbols` pass the same way.

- **Owner reads:** each `group`: the `keeper` row and its `duplicate` rows,
  `skipped` entries with the reason in `detail` (no class, two canonical
  entries, names stating different classes, polarised two-pad), and for `--symbols` the
  `stale` pin/pad acceptances.
- **Rollback:** restore each archived `duplicate` (`entry_id`) with
  `POST /api/eda/footprints/{id}/restore` or `/api/eda/symbols/{id}/restore`,
  then point each `repoint` row's target (`target_type`, `target_id`) back at
  its duplicate: a `part_eda` row via `PUT /api/parts/{id}/eda` (with
  `override_reason`), a package map via
  `PUT /api/categories/{id}/package-footprints/{package}`, a category default
  symbol via `PATCH /api/categories/{id}`. Moved footprint pin/pad
  acceptances are not reversed by this; restore the dump if they matter.
  Audit: `eda.footprint_dedupe`, `eda.symbol_dedupe`.

### 8. `part-rename --strip-role`

Renames parts whose name carries a project role to the canonical name, else
the MPN plus any generic function; keeps the old name in the `alias` custom
field and appends `named by role: <role>` to the notes
(`backend/app/domain/parts/services/part_role_strip.py:134`). `--apply`
requires `--report`; `--strip-role` goes on both runs and refuses
`--include-free`.

- **Owner reads:** every `review` row (left alone, for the owner to rename by
  hand), `skip` rows (`no_target`, `alias_exists`), and each `rename` row's
  `new_name`. The detector's word lists are heuristic; a wrong `rename` is a
  reason to fix `backend/app/domain/parts/name_roles.py` and its table test
  before applying, not to apply and repair.
- **Rollback:** for each `rename` row, `PATCH /api/parts/{id}` the name back
  to `old_name` (a PATCH that sets a role name is refused, so restore from the
  dump if many rows are involved), delete the part's `alias` custom field, and
  remove the `named by role:` line from its notes. Audit: `part.bulk_renamed`
  with `mode=strip_role`.

## Verify

- Every step's second dry run reports nothing left to do.
- `GET /api/parts/{id}/eda` on a moved 0402 capacitor reports
  `symbol_source: category` and `footprint_source: package_map`; the CAD tab's
  "Where KiCad gets it from" card says the same.
- The KiCad library (`/kicad-api/v1/parts/{id}.json`) still lists every part
  it listed before; a part that dropped out lost its symbol and needs its
  step's rollback.
- The audit trail has the rows each step names, one per changed workspace
  (one per part for `category-refine`):

  ```bash
  sudo -u deploy docker compose -f docker-compose.prod.yml --env-file .env.prod \
      exec db psql -U stockmgr stockmgr -c \
      "SELECT action, count(*) FROM audit_log \
       WHERE action IN ('category.seed','category.cad_wired','part.category_refined', \
       'eda.symbol_collapse','eda_symbol.archived','eda.footprint_collapse', \
       'eda.footprint_dedupe','eda.symbol_dedupe','part.bulk_renamed') \
       GROUP BY action"
  ```

## Post-mortem

Record the workspace, each step's counts, and every row the owner overruled
(a `stayed` part filed by hand, a `flagged` footprint cleared anyway, a
`review` name renamed). An overruled row that a rule could have decided
belongs in that job's rule table and its test before the next workspace.
