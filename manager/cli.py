"""CLI entrypoint to trigger a Testmate workflow run or inspect its graph."""

from __future__ import annotations

import argparse
import logging
import os
from pathlib import Path

from dotenv import load_dotenv

from manager.tracing import format_tracing_status, get_tracing_config
from manager.workflow import PIPELINE_STEPS, get_workflow_mermaid, run_workflow
from models.contracts import FaultInjection, RunRequest
from models.runlog import RunStatus, StepRecord
from runlog.store import SqliteRunLogStore
from runlog.timeline import format_timeline


def build_parser() -> argparse.ArgumentParser:
    """Create the argument parser for running the Testmate workflow."""
    parser = argparse.ArgumentParser(
        prog="testmate-run",
        description="Run the Testmate LangGraph workflow and log all steps.",
    )
    parser.add_argument(
        "--repo-ref",
        default="HEAD",
        help="Git ref or branch name for the run (default: HEAD).",
    )
    parser.add_argument(
        "--diff-file",
        default=None,
        help="Optional path to a git diff file to include in the run request.",
    )
    parser.add_argument(
        "--fail-step",
        choices=PIPELINE_STEPS,
        default=None,
        help="Inject a purposeful failure on the named step to verify timeline reporting.",
    )
    parser.add_argument(
        "--fail-mode",
        choices=("schema", "runtime", "handoff"),
        default="schema",
        help="Failure mode when --fail-step is set (default: schema).",
    )
    parser.add_argument(
        "--db",
        default=None,
        help="Optional path to SQLite runlog database (overrides TESTMATE_DB_PATH).",
    )
    parser.add_argument(
        "--watch",
        action="store_true",
        help="Print each step status live as the workflow progresses.",
    )
    parser.add_argument(
        "--show-graph",
        action="store_true",
        help="Print the compiled LangGraph workflow as a Mermaid diagram and exit.",
    )
    parser.add_argument(
        "--verbose",
        "-v",
        action="store_true",
        help="Print verbose input/output JSON payloads in the resulting timeline.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    """Execute one Testmate workflow run and display its recorded timeline."""
    load_dotenv()
    level_name = os.getenv("TESTMATE_LOG_LEVEL", "WARNING").upper()
    logging.basicConfig(
        level=getattr(logging, level_name, logging.WARNING),
        format="%(levelname)s %(name)s: %(message)s",
    )

    parser = build_parser()
    args = parser.parse_args(argv)

    if args.show_graph:
        print(get_workflow_mermaid())
        return 0

    diff_text = ""
    if args.diff_file:
        diff_text = Path(args.diff_file).read_text(encoding="utf-8")

    fault = (
        FaultInjection(step_name=args.fail_step, mode=args.fail_mode)
        if args.fail_step
        else None
    )
    store = SqliteRunLogStore(db_path=args.db)
    on_step = _print_live_step if args.watch else None
    result = run_workflow(
        RunRequest(repo_ref=args.repo_ref, diff_text=diff_text),
        store=store,
        fault=fault,
        on_step=on_step,
    )
    if args.watch:
        print()

    trace_status = format_tracing_status(get_tracing_config(load_env=False))
    detail = store.get_run(result.run_id)
    if detail is not None:
        print(format_timeline(detail, verbose=args.verbose))
        print(f"Tracing  : {trace_status}")
        print()
    db_flag = f" --db {args.db}" if args.db else ""
    print(f"Inspect anytime: testmate-timeline {result.run_id}{db_flag}")
    return 0 if result.status == RunStatus.PASSED else 1


def _print_live_step(step: StepRecord) -> None:
    total = len(PIPELINE_STEPS)
    status = step.status.value.upper()
    print(
        f"[{step.step_order}/{total}] {step.step_name:<18} -> "
        f"{status} ({step.duration_ms:.2f} ms)"
    )


if __name__ == "__main__":
    raise SystemExit(main())
