from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .database import Database
from .models import RunConfig
from .pipeline import Pipeline
from .reports import export_run
from .resolution import rebuild_best_objects

DEFAULT_TARGET_KEYWORDS_DB = (
    Path(__file__).resolve().parents[2]
    / "input"
    / "targetkeywords_allp3spectra_20261014T162800Z.sqlite"
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="eso-object-types",
        description="Enrich ESO reduced spectra with SIMBAD object types.",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    run = subparsers.add_parser("run", help="Run or resume enrichment")
    run.add_argument("--limit", type=int, default=50)
    run.add_argument("--min-radius-arcsec", type=float, default=1.0)
    run.add_argument("--simbad-batch-size", type=int, default=50_000)
    run.add_argument("--simbad-alias-batch-size", type=int, default=10_000)
    run.add_argument("--retries", type=int, default=5)
    run.add_argument("--database", default="output/eso_object_types.sqlite")
    run.add_argument("--output-dir", default="output")
    run.add_argument("--resume-run")
    positions = run.add_mutually_exclusive_group()
    positions.add_argument(
        "--target-keywords-db",
        default=str(DEFAULT_TARGET_KEYWORDS_DB),
        help=(
            "Prepared TELTARG SQLite (input/README.md); its corrected J2000 "
            "positions replace ObsCore s_ra/s_dec as search centres when usable "
            "(default: %(default)s)"
        ),
    )
    positions.add_argument(
        "--tap-only",
        action="store_true",
        help="Search at ObsCore s_ra/s_dec only, ignoring TELTARG positions",
    )
    run.add_argument(
        "--eso-endpoint", default="https://archive.eso.org/tap_obs"
    )
    run.add_argument(
        "--simbad-endpoint",
        default="https://simbad.cds.unistra.fr/simbad/sim-tap",
    )

    report = subparsers.add_parser(
        "report", help="Re-export CSV files for an existing run"
    )
    report.add_argument("--database", default="output/eso_object_types.sqlite")
    report.add_argument("--run-id")
    report.add_argument("--output-dir", default="output")
    dashboard = subparsers.add_parser(
        "dashboard", help="Serve the read-only local spectrum monitor"
    )
    dashboard.add_argument("--database", default="output/eso_object_types.sqlite")
    dashboard.add_argument("--port", type=int, default=8765)
    dashboard.add_argument("--expected-interval-hours", type=float)
    return parser


def run_command(args: argparse.Namespace) -> int:
    config = RunConfig(
        limit=args.limit,
        min_radius_arcsec=args.min_radius_arcsec,
        simbad_batch_size=args.simbad_batch_size,
        simbad_alias_batch_size=args.simbad_alias_batch_size,
        retries=args.retries,
        eso_endpoint=args.eso_endpoint,
        simbad_endpoint=args.simbad_endpoint,
        output_dir=args.output_dir,
        target_keywords_db=(
            None if args.tap_only else str(Path(args.target_keywords_db).resolve())
        ),
    )
    database = Database(args.database)
    try:
        run_id, exit_code, summary = Pipeline(database, config).run(
            resume_run=args.resume_run
        )
        print(f"run_id: {run_id}")
        print(json.dumps(summary, indent=2, sort_keys=True))
        return exit_code
    finally:
        database.close()


def report_command(args: argparse.Namespace) -> int:
    database = Database(args.database)
    try:
        run_id = args.run_id or database.latest_run_id()
        if run_id is None:
            raise ValueError("the database contains no runs")
        row = database.get_run(run_id)
        if row is None:
            raise ValueError(f"run {run_id!r} does not exist")
        config = RunConfig.from_dict(json.loads(row["config_json"]))
        rebuild_best_objects(database, run_id)
        path, summary = export_run(
            database.connection,
            run_id,
            args.output_dir,
            config.simbad_batch_size,
        )
        print(f"exports: {path}")
        print(json.dumps(summary, indent=2, sort_keys=True))
        return 0
    finally:
        database.close()


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        if args.command == "run":
            return run_command(args)
        if args.command == "report":
            return report_command(args)
        if args.command == "dashboard":
            from .dashboard import serve_dashboard

            return serve_dashboard(
                args.database, args.port, args.expected_interval_hours
            )
    except (OSError, ValueError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
    parser.error(f"unknown command: {args.command}")
    return 2
