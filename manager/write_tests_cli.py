"""CLI command to run the Stage 2 test_writer step by hand on a real git diff."""

from __future__ import annotations

import argparse
import logging
import os
import subprocess
import sys
from pathlib import Path

from dotenv import load_dotenv

from manager.test_writer_eval import format_scorecard
from manager.test_writer_step import run_write_tests_step
from manager.tracing import format_tracing_status, get_tracing_config
from models.runlog import RunStatus
from runlog.store import SqliteRunLogStore
from runlog.timeline import format_timeline


def build_parser() -> argparse.ArgumentParser:
    """Create the argument parser for running the standalone test_writer step."""
    parser = argparse.ArgumentParser(
        prog="testmate-write-tests",
        description="Run Testmate's test_writer specialist on a git diff and notes folder.",
    )
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument(
        "--diff-file",
        default=None,
        help="Path to a git diff file.",
    )
    source.add_argument(
        "--git-range",
        default=None,
        help="Git revision range to read via read-only `git diff` (e.g. HEAD~1..HEAD).",
    )
    parser.add_argument(
        "--repo-ref",
        default="HEAD",
        help="Label stored in the run log for this change (default: HEAD).",
    )
    parser.add_argument(
        "--notes-dir",
        default="notes",
        help="Folder containing Markdown memory notes (default: notes).",
    )
    parser.add_argument(
        "--out-dir",
        default=None,
        help="Directory where generated .py test files are written.",
    )
    parser.add_argument(
        "--db",
        default=None,
        help="Optional path to SQLite runlog database (overrides TESTMATE_DB_PATH).",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        dest="as_json",
        help="Print the WriteTestsStepResult as JSON.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    """Execute the standalone test_writer step and display its runlog timeline."""
    load_dotenv()
    level_name = os.getenv("TESTMATE_LOG_LEVEL", "WARNING").upper()
    logging.basicConfig(
        level=getattr(logging, level_name, logging.WARNING),
        format="%(levelname)s %(name)s: %(message)s",
    )

    parser = build_parser()
    args = parser.parse_args(argv)

    if args.diff_file:
        diff_text = Path(args.diff_file).read_text(encoding="utf-8")
    else:
        proc = subprocess.run(
            ["git", "diff", args.git_range],
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode != 0:
            print(f"Error: git diff failed: {proc.stderr.strip()}", file=sys.stderr)
            return 1
        diff_text = proc.stdout

    store = SqliteRunLogStore(db_path=args.db)
    try:
        result = run_write_tests_step(
            diff_text=diff_text,
            repo_ref=args.repo_ref,
            notes_dir=args.notes_dir,
            output_dir=args.out_dir,
            store=store,
        )
    except (FileNotFoundError, ValueError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    if args.as_json:
        print(result.model_dump_json(indent=2))
        return 0 if result.status == RunStatus.PASSED else 1

    detail = store.get_run(result.run_id)
    if detail is not None:
        print(format_timeline(detail))
    if result.written_files:
        print("\nGenerated files (not executed — Jenkins runs tests):")
        for path in result.written_files:
            print(f"  - {path}")
    if result.scorecard is not None:
        print()
        print(format_scorecard(result.scorecard))
    print(f"Tracing  : {format_tracing_status(get_tracing_config(load_env=False))}")
    db_flag = f" --db {args.db}" if args.db else ""
    print(f"\nInspect anytime: testmate-timeline {result.run_id}{db_flag}")
    return 0 if result.status == RunStatus.PASSED else 1


if __name__ == "__main__":
    raise SystemExit(main())
