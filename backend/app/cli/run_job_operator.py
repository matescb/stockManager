"""The jobs a human runs by hand, and the flags only they read.

Split out of `run_job.py` for the 800-line ceiling, on the seam the
registry already draws: a SCHEDULED job is a one-line adapter over a
domain service and stays next to the registry, while an operator-run one
carries a report file, a `--apply` gate and — for two of them — flags no
other job understands. That is the half that keeps growing.

`run_job.py` imports this module at module level, so nothing here may
import back from it; the vocabulary they share lives in
`run_job_options.py`. Domain services are imported INSIDE each adapter,
not at the top, so the heartbeat probe still loads the CLI without
pulling in sqlalchemy (`tests/test_run_job_probe_imports.py`).
"""
from __future__ import annotations

import argparse
from collections.abc import Mapping
from typing import TYPE_CHECKING

from app.cli.run_job_options import (
    JobConfigError,
    JobHaltedError,
    JobOptions,
    JobSpec,
    report_stream,
)

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

__all__ = [
    "EXTRA_FLAGS",
    "PARAMETRIC_CAD_JOBS",
    "add_operator_arguments",
    "run_cad_wire_job",
    "run_category_refine_job",
    "run_footprint_dedupe_job",
    "run_category_seed_job",
    "run_footprint_collapse_job",
    "run_model_placement_fit_job",
    "run_part_rename_job",
    "run_provider_refresh_job",
    "run_spec_normalize_job",
    "run_symbol_collapse_job",
]


def run_category_seed_job(db: Session, options: JobOptions) -> int:
    from app.domain.categories.seed import run_category_seed

    with report_stream(options) as stream:
        return run_category_seed(
            db,
            apply=options.apply,
            workspace_id=options.workspace_id,
            stream=stream,
        )


def run_category_refine_job(db: Session, options: JobOptions) -> int:
    from app.domain.categories.refine import run_category_refine

    with report_stream(options) as stream:
        return run_category_refine(
            db,
            apply=options.apply,
            workspace_id=options.workspace_id,
            stream=stream,
        )


def run_cad_wire_job(db: Session, options: JobOptions) -> int:
    from app.domain.categories.cad_wire import run_cad_wire

    with report_stream(options) as stream:
        return run_cad_wire(
            db,
            apply=options.apply,
            workspace_id=options.workspace_id,
            adopt_name_held=options.adopt_name_held,
            stream=stream,
        )


def run_symbol_collapse_job(db: Session, options: JobOptions) -> int:
    from app.domain.eda.symbol_collapse import run_symbol_collapse

    with report_stream(options) as stream:
        return run_symbol_collapse(
            db,
            apply=options.apply,
            archive_orphans=options.archive_orphans,
            workspace_id=options.workspace_id,
            stream=stream,
        )


def run_footprint_collapse_job(db: Session, options: JobOptions) -> int:
    from app.domain.eda.footprint_collapse import run_footprint_collapse

    with report_stream(options) as stream:
        return run_footprint_collapse(
            db,
            apply=options.apply,
            workspace_id=options.workspace_id,
            tolerance=options.tolerance_mm,
            trust_stock_names=options.trust_stock_names,
            stream=stream,
        )


def run_footprint_dedupe_job(db: Session, options: JobOptions) -> int:
    from app.domain.eda.footprint_dedupe import run_footprint_dedupe

    with report_stream(options) as stream:
        return run_footprint_dedupe(
            db,
            apply=options.apply,
            workspace_id=options.workspace_id,
            symbols=options.symbols,
            stream=stream,
        )


def run_model_placement_fit_job(db: Session, options: JobOptions) -> int:
    from app.domain.eda.model_placement_job import run_model_placement_fit

    with report_stream(options) as stream:
        return run_model_placement_fit(
            db,
            apply=options.apply,
            workspace_id=options.workspace_id,
            stream=stream,
        )


def run_spec_normalize_job(db: Session, options: JobOptions) -> int:
    from app.domain.parts.services.spec_normalize import normalize_specs

    # A `--workspace` that names nothing raises `UnknownWorkspaceError`,
    # a `LookupError` — the shape `main` already turns into exit 2 for the
    # other operator-run jobs. Nothing to translate here.
    with report_stream(options) as stream:
        outcome = normalize_specs(
            db,
            apply=options.apply,
            workspace_id=options.workspace_id,
            stream=stream,
        )
    return outcome.changes


def run_part_rename_job(db: Session, options: JobOptions) -> int:
    from app.domain.parts.services.part_rename import rename_parts

    if options.strip_role:
        if options.include_free:
            raise JobConfigError(
                "--strip-role and --include-free are separate sweeps; run them apart"
            )
        from app.domain.parts.services.part_role_strip import strip_roles

        with report_stream(options) as stream:
            counts = strip_roles(
                db,
                apply=options.apply,
                workspace_id=options.workspace_id,
                stream=stream,
            )
        return counts.renamed

    # A `--workspace` that names nothing raises `UnknownWorkspaceError`,
    # the same `LookupError` the other operator-run jobs raise and `main`
    # already reports as a usage error.
    with report_stream(options) as stream:
        outcome = rename_parts(
            db,
            apply=options.apply,
            include_free=options.include_free,
            workspace_id=options.workspace_id,
            stream=stream,
        )
    return outcome.counts.renamed


def run_provider_refresh_job(db: Session, options: JobOptions) -> int:
    from app.domain.parts.services.provider_refresh_job import (
        DEFAULT_SLEEP_MS,
        ProviderQuotaExhausted,
        SweepAlreadyRunning,
        refresh_linked_parts,
        sweep_lock,
    )

    # A `--workspace` that names nothing raises `UnknownWorkspaceError`,
    # the `LookupError` shape `main` already reports as a usage error.
    try:
        # The lock is taken OUTSIDE `report_stream`, and the order is the
        # point: opening the report truncates it, so a run that is not
        # allowed to start would otherwise destroy the CSV belonging to
        # the sweep that IS running before finding out it may not run.
        with sweep_lock(db), report_stream(options) as stream:
            try:
                outcome = refresh_linked_parts(
                    db,
                    apply=options.apply,
                    workspace_id=options.workspace_id,
                    stream=stream,
                    limit=options.limit,
                    only_uncategorized=options.only_uncategorized,
                    link_missing_providers=options.link_missing_providers,
                    include_unlinked=options.include_unlinked or options.only_unlinked,
                    only_unlinked=options.only_unlinked,
                    sleep_ms=(
                        options.sleep_ms
                        if options.sleep_ms is not None
                        else DEFAULT_SLEEP_MS
                    ),
                    lock_held=True,
                )
            except ProviderQuotaExhausted as exc:
                # Translated at the boundary rather than raised from the
                # domain: `JobHaltedError` is the CLI's vocabulary for "a
                # job stopped on purpose and the exit code should say so",
                # and a domain service has no business importing it.
                raise JobHaltedError(str(exc)) from exc
    except SweepAlreadyRunning as exc:
        # Exit 2 with a message, not exit 0 with an empty report: for a
        # job whose purpose is to change a few hundred parts, "nothing to
        # do" is the most misleading answer available.
        raise JobConfigError(str(exc)) from exc
    return outcome.refreshed


#: `JobOptions` attributes a job opts into through `JobSpec.extra_flags`,
#: mapped to the parsed value that means "the operator did not pass it".
#:
#: A mapping rather than a list of names because "not given" is not the
#: same as "falsy" for every flag: `--sleep-ms 0` is an operator turning
#: the throttle off, and reading it as an absent flag would let it be
#: silently accepted by a job that does not understand it — the exact
#: failure mode this whole surface exists to avoid.
EXTRA_FLAGS: Mapping[str, object] = {
    "include_free": False,
    "strip_role": False,
    "limit": None,
    "only_uncategorized": False,
    "link_missing_providers": False,
    "include_unlinked": False,
    "only_unlinked": False,
    "sleep_ms": None,
    "adopt_name_held": False,
    "archive_orphans": False,
    "tolerance_mm": None,
    "trust_stock_names": False,
    "symbols": False,
}


def add_operator_arguments(parser: argparse.ArgumentParser) -> None:
    """Declare the flags only some operator-run jobs read.

    The parser is shared by every job, so argparse accepts all of
    these for all of them; `EXTRA_FLAGS` is what lets `run_job`
    refuse one by name for a job that does not declare it, which is
    the whole point of offering them here rather than per job.
    """
    parser.add_argument(
        "--include-free",
        action="store_true",
        help=(
            "part-rename only: also rename parts whose name is free text. "
            "Off by default — a hand-typed name is somebody's deliberate "
            "choice — and the report lists them either way."
        ),
    )
    parser.add_argument(
        "--strip-role",
        action="store_true",
        help=(
            "part-rename only: rename parts whose name carries a project "
            "role (' - decoupling', 'for <project>', R12, VCC_3V3) to the "
            "template name or MPN, keeping the old name as an alias and the "
            "role in the notes. Unsure names are listed as 'review'."
        ),
    )
    parser.add_argument(
        "--limit",
        metavar="N",
        type=int,
        default=None,
        help=(
            "provider-refresh only: stop after this many parts, across the "
            "whole run. Every call it makes comes out of a metered daily "
            "allowance, so trying ten first is the normal way to start."
        ),
    )
    parser.add_argument(
        "--only-uncategorized",
        action="store_true",
        help=(
            "provider-refresh only: restrict the sweep to parts with no "
            "category, which are the ones with the most to gain."
        ),
    )
    parser.add_argument(
        "--link-missing-providers",
        action="store_true",
        help=(
            "provider-refresh only: also ask every provider this workspace "
            "has credentials for that the part is not linked to, and link it "
            "on an exact-MPN hit. Costs one extra call per part per provider."
        ),
    )
    parser.add_argument(
        "--include-unlinked",
        action="store_true",
        help=(
            "provider-refresh only: also visit active parts that no "
            "provider has ever been linked to, trying the primary first "
            "and then every secondary with credentials. On a hit the "
            "primary claims the part, filling only the columns it left "
            "empty. Costs one call per part per provider."
        ),
    )
    parser.add_argument(
        "--only-unlinked",
        action="store_true",
        help=(
            "provider-refresh only: visit ONLY the parts no provider has "
            "ever been linked to (implies --include-unlinked), so linking "
            "local parts does not re-refresh every linked one."
        ),
    )
    parser.add_argument(
        "--sleep-ms",
        metavar="MS",
        type=int,
        default=None,
        help=(
            "provider-refresh only: milliseconds between provider calls "
            "(default 750). 0 turns the throttle off."
        ),
    )
    parser.add_argument(
        "--adopt-name-held",
        action="store_true",
        help=(
            "cad-wire only: also wire a canonical name that a non-canonical "
            "hosted entry (a vendor import, a hand upload) holds. Off by "
            "default: those are reported as name_held for the owner to judge."
        ),
    )
    parser.add_argument(
        "--archive-orphans",
        action="store_true",
        help=(
            "symbol-collapse only: also archive (never delete) the hosted "
            "symbols no part and no category references any more, including "
            "the ones this run frees. Canonical library entries are never "
            "archived. Listed in the report as would_archive / archived."
        ),
    )
    parser.add_argument(
        "--tolerance-mm",
        metavar="MM",
        type=float,
        default=None,
        help=(
            "footprint-collapse only: the largest pad size or position delta, "
            "in mm, a part's own footprint may have against the package-mapped "
            "one and still be cleared (default 0.15). Larger deltas are flagged."
        ),
    )
    parser.add_argument(
        "--trust-stock-names",
        action="store_true",
        help=(
            "footprint-collapse only: clear an external stock footprint ref "
            "whose entry name matches the package-mapped footprint, although "
            "its geometry cannot be compared. Off by default: such parts are "
            "flagged."
        ),
    )
    parser.add_argument(
        "--symbols",
        action="store_true",
        help=(
            "footprint-dedupe only: deduplicate hosted symbols (by pin "
            "signature) instead of footprints."
        ),
    )


#: The parametric-CAD operator jobs (plan phases 2 and 3), merged into
#: `JOBS`. Declared here, next to their adapters, so `run_job.py` stays
#: under the 800-line ceiling. Run order on a workspace: category-seed →
#: cad-wire → category-refine → spec-normalize → symbol-collapse →
#: footprint-collapse → footprint-dedupe (docs/runbooks/parametric-cad-rollout.md).
PARAMETRIC_CAD_JOBS: Mapping[str, JobSpec] = {
    "category-refine": JobSpec(
        name="category-refine",
        owner="backend/categories",
        cadence="manual (operator-run)",
        idempotency=(
            "Moves an active part filed directly under a seed root "
            "(Capacitors, Diodes, Inductors, Transistors) into the seed leaf "
            "its stored description and specs name, only when all the "
            "evidence agrees on one leaf. A moved part is no longer under the "
            "root, so a second run proposes nothing new. Never touches a part "
            "filed below a root. The CSV ends with the gap list: "
            "parametric-class parts with no usable package spec. Writes "
            "nothing at all without --apply, which it refuses without --report."
        ),
        run=run_category_refine_job,
        takes_options=True,
        # It rewrites `parts.category_id` in place; the CSV's `before`
        # column is the record of where each part was.
        requires_report=True,
    ),
    "cad-wire": JobSpec(
        name="cad-wire",
        owner="backend/categories",
        cadence="manual (operator-run)",
        idempotency=(
            "Sets a wired category's default_symbol_id only where it is NULL "
            "and creates only the package-map rows the category is missing, "
            "from the canonical entry list. A value pointing elsewhere is "
            "reported as kept, never overwritten; a canonical name held by a "
            "non-canonical entry is reported, not wired, without "
            "--adopt-name-held. A second run sets nothing. Writes nothing at "
            "all without --apply."
        ),
        run=run_cad_wire_job,
        takes_options=True,
        extra_flags=("adopt_name_held",),
    ),
    "footprint-collapse": JobSpec(
        name="footprint-collapse",
        owner="backend/eda",
        cadence="manual (operator-run)",
        idempotency=(
            "Clears a part's own footprint (hosted or external ref) where its "
            "package resolves through a category package map and the pads "
            "agree within --tolerance-mm; flags the rest. A cleared part no "
            "longer matches, so a second run reports only the flagged ones. "
            "Writes nothing without --apply, which it refuses without --report."
        ),
        run=run_footprint_collapse_job,
        takes_options=True,
        # It clears a typed external ref; the CSV is its only record.
        requires_report=True,
        extra_flags=("tolerance_mm", "trust_stock_names"),
    ),
    "footprint-dedupe": JobSpec(
        name="footprint-dedupe",
        owner="backend/eda",
        cadence="manual (operator-run)",
        idempotency=(
            "Groups active hosted footprints (or, with --symbols, symbols) "
            "whose geometry signature, 3D model reference and class are all "
            "equal, repoints every reference to the group's keeper and "
            "archives the rest. Archived entries are not read, so a second "
            "run finds no group. Nothing is deleted. Writes nothing at all "
            "without --apply, which it refuses without --report."
        ),
        run=run_footprint_dedupe_job,
        takes_options=True,
        # It repoints part_eda / package maps / category defaults in
        # place; the CSV's `repoint` rows are the only record of which
        # reference pointed at which archived duplicate.
        requires_report=True,
        extra_flags=("symbols",),
    ),
}
