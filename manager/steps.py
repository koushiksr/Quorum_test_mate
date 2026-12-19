"""Stage 1 placeholder step functions (no AI yet)."""

from __future__ import annotations

from typing import Any

from models.contracts import (
    FailureAnalystInput,
    FaultInjection,
    JenkinsRunInput,
    ReportWriterInput,
    TestReviewerInput,
    TestWriterInput,
)


def placeholder_write_tests(
    inp: TestWriterInput,
    fault: FaultInjection | None = None,
) -> dict[str, Any]:
    """Produce a placeholder pytest plan and file list from the incoming run request."""
    _maybe_inject_failure("write_tests", fault)
    return {
        "generated_files": ["tests/generated/test_placeholder_smoke.py"],
        "plan_summary": f"Placeholder test plan for ref {inp.repo_ref}",
        "handoff": _handoff(
            from_step="write_tests",
            done=f"Drafted 1 placeholder test plan for {inp.repo_ref}",
            done_source="placeholder:write_tests",
            why="Stage 1 validates workflow contracts before enabling LLM test generation",
            why_source="stage1:spec",
            still_open="Review generated test plan and file paths",
            open_source="step:write_tests",
        ),
    }


def placeholder_review_tests(
    inp: TestReviewerInput,
    fault: FaultInjection | None = None,
) -> dict[str, Any]:
    """Produce a placeholder review decision approving (or rejecting on fault) the draft."""
    _maybe_inject_failure("review_tests", fault)
    if fault is not None and fault.step_name == "review_tests" and fault.mode == "reject":
        return {
            "approved": False,
            "fix_list": ["Replace placeholder assertion with a real check tied to the diff."],
            "handoff": _handoff(
                from_step="review_tests",
                done="Rejected placeholder tests with 1 fix item",
                done_source="placeholder:review_tests",
                why="Simulated reviewer rejection to exercise the LangGraph fix loop",
                why_source="fault:reject",
                still_open="Revise tests and resubmit for review",
                open_source="step:review_tests",
            ),
        }
    return {
        "approved": True,
        "fix_list": [],
        "handoff": _handoff(
            from_step="review_tests",
            done=f"Approved {len(inp.generated_files)} placeholder test file(s)",
            done_source="placeholder:review_tests",
            why="Schema-valid test plan meets Stage 1 placeholder criteria",
            why_source="step:write_tests",
            still_open="Execute approved tests in Jenkins",
            open_source="step:review_tests",
        ),
    }


def placeholder_run_jenkins(
    inp: JenkinsRunInput,
    fault: FaultInjection | None = None,
) -> dict[str, Any]:
    """Simulate a Jenkins execution result on the approved test list."""
    _maybe_inject_failure("run_jenkins", fault)
    return {
        "build_number": 101,
        "environment_ok": True,
        "total_tests": len(inp.test_files),
        "failed_tests": 0,
        "log_excerpt": f"Simulated Jenkins run #101 completed for {len(inp.test_files)} file(s).",
        "handoff": _handoff(
            from_step="run_jenkins",
            done="Completed placeholder Jenkins build #101 with 0 failures",
            done_source="placeholder:jenkins#101",
            why="Verify downstream failure-analysis handoff contract",
            why_source="stage1:spec",
            still_open="Summarize Jenkins outcome in failure analysis",
            open_source="step:run_jenkins",
        ),
    }


def placeholder_analyze_failures(
    inp: FailureAnalystInput,
    fault: FaultInjection | None = None,
) -> dict[str, Any]:
    """Simulate root-cause grouping over Jenkins logs."""
    _maybe_inject_failure("analyze_failures", fault)
    return {
        "failure_groups": [],
        "flaky_tests": [],
        "handoff": _handoff(
            from_step="analyze_failures",
            done=f"Analyzed Jenkins build #{inp.build_number}: {inp.failed_tests} failure(s)",
            done_source=f"placeholder:jenkins#{inp.build_number}",
            why="Confirm environment and test failure classification schema",
            why_source="stage1:spec",
            still_open="Render compact HTML summary report",
            open_source="step:analyze_failures",
        ),
    }


def placeholder_write_report(
    inp: ReportWriterInput,
    fault: FaultInjection | None = None,
) -> dict[str, Any]:
    """Simulate writing the final QA summary report metadata."""
    _maybe_inject_failure("write_report", fault)
    return {
        "report_path": f".testmate/reports/{inp.run_id}.html",
        "summary": (
            f"Placeholder report for build #{inp.build_number}: "
            f"{len(inp.failure_groups)} group(s), {len(inp.flaky_tests)} flaky."
        ),
        "handoff": _handoff(
            from_step="write_report",
            done=f"Prepared placeholder report path for run {inp.run_id}",
            done_source="placeholder:write_report",
            why="Complete end-to-end Stage 1 pipeline contract check",
            why_source="stage1:spec",
        ),
    }


def _maybe_inject_failure(step_name: str, fault: FaultInjection | None) -> None:
    if fault is None or fault.step_name != step_name:
        return
    if fault.mode == "runtime":
        raise RuntimeError(f"Injected runtime failure inside '{step_name}'")


def inject_bad_output(
    step_name: str,
    fault: FaultInjection | None,
    valid_output: dict[str, Any],
) -> dict[str, Any]:
    """Return intentionally schema-invalid output when schema fault mode targets step_name."""
    if fault is not None and fault.step_name == step_name and fault.mode == "schema":
        return {
            "unexpected_field": "invalid-payload",
            "approved": "not-a-boolean",
        }
    return valid_output


def _handoff(
    *,
    from_step: str,
    done: str,
    done_source: str,
    why: str,
    why_source: str,
    still_open: str | None = None,
    open_source: str | None = None,
) -> dict[str, Any]:
    open_items = (
        [{"text": still_open, "source": open_source}]
        if still_open and open_source
        else []
    )
    return {
        "from_step": from_step,
        "what_was_done": [{"text": done, "source": done_source}],
        "why": [{"text": why, "source": why_source}],
        "what_is_still_open": open_items,
    }
