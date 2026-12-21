"""CLI entrypoint to trigger the unified Testmate LangGraph workflow."""

from __future__ import annotations

import argparse
import logging
import os
import subprocess
import sys
from pathlib import Path

from dotenv import load_dotenv

from manager.agent_steps import AgentRuntime
from manager.products import load_product
from manager.tracing import format_tracing_status, get_tracing_config
from manager.workflow import PIPELINE_STEPS, WorkflowState, get_workflow_mermaid, run_workflow
from models.contracts import FaultInjection, RunRequest
from models.runlog import RunStatus, StepRecord
from runlog.store import SqliteRunLogStore
from runlog.timeline import format_timeline


def build_parser() -> argparse.ArgumentParser:
    """Create the argument parser for running the Testmate LangGraph workflow."""
    parser = argparse.ArgumentParser(
        prog="testmate-run",
        description="Run the unified Testmate LangGraph workflow and log every step and loop.",
    )
    parser.add_argument(
        "--mode",
        choices=("placeholder", "live"),
        default="placeholder",
        help="Use deterministic placeholder steps or live specialist LLM agents.",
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
        "--git-range",
        default=None,
        help="Optional git revision range read via `git diff` (e.g. HEAD~1..HEAD).",
    )
    parser.add_argument(
        "--commit-repo",
        default=None,
        help="Local git repo where approved tests are committed onto branch testmate/<run_id>.",
    )
    parser.add_argument(
        "--push-branch",
        action="store_true",
        help="Push the committed testmate/<run_id> branch to origin.",
    )
    parser.add_argument(
        "--notes-dir",
        default="notes",
        help="Folder containing Markdown memory notes (default: notes).",
    )
    parser.add_argument(
        "--product",
        default=None,
        help="Product profile ID under products/ (e.g. ai_job_bot, windows_desktop_sample).",
    )
    parser.add_argument(
        "--agent-strategy",
        choices=("auto", "react", "single_shot"),
        default=None,
        help="Specialist execution strategy (default: TESTMATE_AGENT_STRATEGY or auto).",
    )
    parser.add_argument(
        "--prompt-version",
        default=None,
        help="External prompt version under prompts/<agent>/ (e.g. v1 or latest).",
    )
    parser.add_argument(
        "--repo-dir",
        default=None,
        help="Optional local repository root for read-only ReAct inspection tools.",
    )
    parser.add_argument(
        "--fail-step",
        choices=PIPELINE_STEPS,
        default=None,
        help="Inject a purposeful failure or review rejection on the named step.",
    )
    parser.add_argument(
        "--fail-mode",
        choices=("schema", "runtime", "handoff", "reject"),
        default="schema",
        help="Failure mode when --fail-step is set (default: schema; reject exercises fix loops).",
    )
    parser.add_argument(
        "--require-approval",
        action="store_true",
        help="Pause for human y/N approval after review_tests approves before Jenkins runs.",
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
        help="Print the compiled LangGraph workflow (including fix loop) as Mermaid and exit.",
    )
    parser.add_argument(
        "--verbose",
        "-v",
        action="store_true",
        help="Print verbose input/output JSON payloads in the resulting timeline.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    """Execute one Testmate LangGraph run and display its recorded timeline."""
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
    elif args.git_range:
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

    fault = (
        FaultInjection(step_name=args.fail_step, mode=args.fail_mode)
        if args.fail_step
        else None
    )
    store = SqliteRunLogStore(db_path=args.db)
    product = load_product(args.product) if args.product else None
    repo_ref = args.repo_ref
    if repo_ref == "HEAD" and product is not None:
        repo_ref = product.repo_ref
    runtime_kwargs: dict[str, object] = {
        "notes_dir": Path(args.notes_dir),
        "commit_repo_dir": Path(args.commit_repo) if args.commit_repo else None,
        "push_branch": args.push_branch,
        "product": product,
        "repo_dir": Path(args.repo_dir) if args.repo_dir else None,
        "store": store,
    }
    if args.agent_strategy is not None:
        runtime_kwargs["agent_strategy"] = args.agent_strategy
    if args.prompt_version is not None:
        runtime_kwargs["prompt_version"] = args.prompt_version
    runtime = AgentRuntime(**runtime_kwargs)  # type: ignore[arg-type]
    approval_cb = _prompt_human_approval if args.require_approval else None
    result = run_workflow(
        RunRequest(repo_ref=repo_ref, diff_text=diff_text),
        mode=args.mode,
        store=store,
        fault=fault,
        runtime=runtime,
        approval_callback=approval_cb,
        on_step=_print_live_step if args.watch else None,
    )
    if args.watch:
        print()

    trace_status = format_tracing_status(get_tracing_config(load_env=False))
    detail = store.get_run(result.run_id)
    if detail is not None:
        print(format_timeline(detail, verbose=args.verbose))
        if runtime.written_files:
            print("\nGenerated files (not executed — Jenkins runs tests):")
            for path in runtime.written_files:
                print(f"  - {path}")
        if runtime.report_path:
            print(f"\nReport   : {runtime.report_path}")
        if runtime.drilldown_path:
            print(f"Drilldown: {runtime.drilldown_path}")
        if runtime.trace_path:
            print(f"ToolTrace: {runtime.trace_path} ({len(runtime.tool_trace)} call(s))")
        print(f"Tracing  : {trace_status}")
        print()
    db_flag = f" --db {args.db}" if args.db else ""
    print(f"Inspect anytime: testmate-timeline {result.run_id}{db_flag}")
    return 0 if result.status == RunStatus.PASSED else 1


def _print_live_step(step: StepRecord) -> None:
    status = step.status.value.upper()
    print(
        f"[#{step.step_order}] {step.step_name:<18} -> "
        f"{status} ({step.duration_ms:.2f} ms)"
    )


def _prompt_human_approval(state: WorkflowState) -> bool:
    reply = input(
        f"review_tests approved files for run {state['run_id']}. Proceed to Jenkins? [y/N]: "
    ).strip().lower()
    return reply in {"y", "yes"}


if __name__ == "__main__":
    raise SystemExit(main())
