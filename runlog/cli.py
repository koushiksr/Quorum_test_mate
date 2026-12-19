"""CLI command for printing a run timeline or listing recent Testmate runs."""

from __future__ import annotations

import argparse
import sys

from runlog.store import SqliteRunLogStore
from runlog.timeline import format_run_list, format_timeline


def build_parser() -> argparse.ArgumentParser:
    """Create the argument parser for the runlog timeline CLI."""
    parser = argparse.ArgumentParser(
        prog="testmate-timeline",
        description="Inspect Testmate runs and print a step-by-step execution timeline.",
    )
    parser.add_argument(
        "run_id",
        nargs="?",
        help="Run ID to inspect as a timeline.",
    )
    parser.add_argument(
        "--list",
        action="store_true",
        dest="list_runs",
        help="List recent runs instead of printing a single timeline.",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=20,
        help="Maximum runs to list when --list is used (default: 20).",
    )
    parser.add_argument(
        "--db",
        default=None,
        help="Optional path to SQLite runlog database (overrides TESTMATE_DB_PATH).",
    )
    parser.add_argument(
        "--verbose",
        "-v",
        action="store_true",
        help="Include full serialized input and output payloads for each step.",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        dest="as_json",
        help="Print the full run record and steps as formatted JSON.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    """Entry point for printing run timelines or listing runs."""
    parser = build_parser()
    args = parser.parse_args(argv)
    store = SqliteRunLogStore(db_path=args.db)

    if args.list_runs:
        print(format_run_list(store.list_runs(limit=args.limit)))
        return 0

    if not args.run_id:
        parser.error("Provide a <run_id> or pass --list.")

    detail = store.get_run(args.run_id)
    if detail is None:
        print(f"Error: run_id '{args.run_id}' was not found in {store.db_path}.", file=sys.stderr)
        return 1

    if args.as_json:
        print(detail.model_dump_json(indent=2))
        return 0

    print(format_timeline(detail, verbose=args.verbose))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
