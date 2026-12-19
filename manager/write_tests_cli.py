"""Thin CLI running only the write_tests node through the unified LangGraph workflow."""

from __future__ import annotations

import argparse
import logging
import os
import subprocess
import sys
from pathlib import Path

from dotenv import load_dotenv

from agents.test_writer import TestWriterAgentOutput
from manager.agent_steps import AgentRuntime
from manager.test_writer_eval import evaluate_test_writer_output, format_scorecard
from manager.tracing import format_tracing_status, get_tracing_config
from manager.workflow import run_workflow
from models.contracts import RunRequest
from models.runlog import RunStatus
from runlog.store import SqliteRunLogStore
from runlog.timeline import format_timeline


def build_parser() -> argparse.ArgumentParser:
    """Create the argument parser for running the write_tests node via LangGraph."""
    parser = argparse.ArgumentParser(
        prog="testmate-write-tests",
        description="Run the test_writer specialist through the LangGraph workflow and stop.",
    )
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--diff-file", default=None, help="Path to a git diff file.")
    source.add_argument(
        "--git-range",
        default=None,
        help="Git revision range read via `git diff` (e.g. HEAD~1..HEAD).",
    )
    parser.add_argument("--repo-ref", default="HEAD", help="Label stored in the run log.")
    parser.add_argument("--notes-dir", default="notes", help="Markdown memory notes folder.")
    parser.add_argument("--out-dir", default=None, help="Output directory for generated .py files.")
    parser.add_argument("--db", default=None, help="SQLite runlog path (overrides env).")
    parser.add_argument("--json", action="store_true", dest="as_json", help="Print result JSON.")
    return parser


def main(argv: list[str] | None = None) -> int:
    """Execute write_tests inside LangGraph, print its timeline and quality scorecard."""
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

    if not diff_text.strip():
        print("Error: diff_text is empty; provide a non-empty git diff.", file=sys.stderr)
        return 1

    store = SqliteRunLogStore(db_path=args.db)
    runtime = AgentRuntime(
        generated_dir=Path(args.out_dir) if args.out_dir else None,
        notes_dir=Path(args.notes_dir),
    )
    result = run_workflow(
        RunRequest(repo_ref=args.repo_ref, diff_text=diff_text, trigger="manual-write-tests"),
        mode="live",
        store=store,
        runtime=runtime,
        stop_after="write_tests",
    )

    if args.as_json:
        print(result.model_dump_json(indent=2))
        return 0 if result.status == RunStatus.PASSED else 1

    detail = store.get_run(result.run_id)
    if detail is not None:
        print(format_timeline(detail))
        if detail.steps and detail.steps[0].output_data is not None:
            validated = TestWriterAgentOutput.model_validate(detail.steps[0].output_data)
            print()
            print(format_scorecard(evaluate_test_writer_output(validated, diff_text=diff_text)))
    if runtime.written_files:
        print("\nGenerated files (not executed — Jenkins runs tests):")
        for path in runtime.written_files:
            print(f"  - {path}")
    print(f"Tracing  : {format_tracing_status(get_tracing_config(load_env=False))}")
    db_flag = f" --db {args.db}" if args.db else ""
    print(f"\nInspect anytime: testmate-timeline {result.run_id}{db_flag}")
    return 0 if result.status == RunStatus.PASSED else 1


if __name__ == "__main__":
    raise SystemExit(main())
