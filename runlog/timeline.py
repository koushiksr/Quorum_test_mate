"""Human-readable timeline formatting for Testmate run logs."""

from __future__ import annotations

import json

from models.runlog import RunDetail, RunRecord, StepRecord, StepStatus

_ROLE_LABELS: dict[str, str] = {
    "write_tests": "Test Author",
    "review_tests": "QA Reviewer",
    "run_jenkins": "Test Lab",
    "analyze_failures": "Triage Engineer",
    "write_report": "Release Reporter",
}

_BADGES: dict[StepStatus, str] = {
    StepStatus.PASSED: "[PASS]",
    StepStatus.FAILED: "[FAIL]",
    StepStatus.SKIPPED: "[SKIP]",
    StepStatus.RUNNING: "[RUN ]",
    StepStatus.PENDING: "[PEND]",
}


def format_timeline(detail: RunDetail, *, verbose: bool = False) -> str:
    """Render one run and its ordered steps as a clear execution timeline."""
    run = detail.run
    total_tokens = sum(s.input_tokens + s.output_tokens for s in detail.steps)
    total_cost = sum(s.token_cost for s in detail.steps)
    lines = [
        f"Run ID   : {run.run_id}",
        f"Status   : {run.status.value.upper()}",
        f"Trigger  : {run.trigger} (ref: {run.repo_ref})",
        f"Started  : {run.started_at.isoformat()}",
        f"Duration : {run.duration_ms:.2f} ms",
        f"Usage    : {total_tokens} tokens (${total_cost:.4f})",
    ]
    if run.error:
        lines.append(f"Failure  : {_first_line(run.error)}")

    lines.append("")
    lines.append("Timeline:")
    if not detail.steps:
        lines.append("  (no steps recorded)")
        return "\n".join(lines)

    for step in detail.steps:
        lines.extend(_format_step(step, verbose=verbose))

    return "\n".join(lines)


def format_run_list(runs: list[RunRecord]) -> str:
    """Render a compact summary table of recent runs."""
    if not runs:
        return "No runs recorded."

    lines = ["RUN ID                       STATUS   DURATION     REF    ERROR"]
    lines.append("-" * 78)
    for run in runs:
        err = _first_line(run.error) if run.error else "-"
        lines.append(
            f"{run.run_id:<28} {run.status.value.upper():<8} "
            f"{run.duration_ms:>8.2f} ms  {run.repo_ref:<6} {err}"
        )
    return "\n".join(lines)


def _format_step(step: StepRecord, *, verbose: bool) -> list[str]:
    badge = _BADGES[step.status]
    role = _ROLE_LABELS.get(step.step_name)
    role_tag = f" [{role}]" if role else ""
    model_label = step.model_used or "none"
    tokens = step.input_tokens + step.output_tokens
    lines = [
        (
            f"  {badge} {step.step_order}. {step.step_name:<18}{role_tag} "
            f"{step.duration_ms:>7.2f} ms | model={model_label} | "
            f"tokens={tokens} (${step.token_cost:.4f})"
        )
    ]

    summary = _handoff_summary(step)
    if summary and step.status == StepStatus.PASSED:
        lines.append(f"         note: {summary}")

    if step.error:
        for err_line in step.error.splitlines():
            lines.append(f"         error: {err_line}")

    if verbose:
        lines.append(f"         input : {json.dumps(step.input_data, default=str)}")
        if step.output_data is not None:
            lines.append(f"         output: {json.dumps(step.output_data, default=str)}")

    return lines


def _handoff_summary(step: StepRecord) -> str | None:
    if not step.output_data:
        return None
    handoff = step.output_data.get("handoff")
    if not isinstance(handoff, dict):
        return None
    done_items = handoff.get("what_was_done")
    if not isinstance(done_items, list) or not done_items:
        return None
    first = done_items[0]
    if not isinstance(first, dict):
        return None
    text = first.get("text")
    source = first.get("source")
    if isinstance(text, str) and isinstance(source, str):
        return f"{text} [source: {source}]"
    return None


def _first_line(text: str) -> str:
    return text.splitlines()[0] if text else ""
