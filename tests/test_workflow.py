"""End-to-end Stage 1 tests for the LangGraph workflow, fault proof, and CLI."""

from __future__ import annotations

from pathlib import Path

import pytest

from manager.cli import main as manager_main
from manager.workflow import PIPELINE_STEPS, get_workflow_mermaid, run_workflow
from models.contracts import FaultInjection, RunRequest
from models.runlog import RunStatus, StepStatus
from runlog.cli import main as timeline_main
from runlog.store import SqliteRunLogStore
from runlog.timeline import format_timeline


def test_workflow_happy_path_runs_all_steps_and_logs_handoffs(tmp_path: Path) -> None:
    store = SqliteRunLogStore(tmp_path / "runlog.db")
    result = run_workflow(
        RunRequest(repo_ref="feature/login", diff_text="diff --git a/app.py b/app.py"),
        store=store,
    )

    assert result.status == RunStatus.PASSED
    assert result.failed_step is None
    assert result.error is None
    assert result.report_path == f".testmate/reports/{result.run_id}.html"

    detail = store.get_run(result.run_id)
    assert detail is not None
    assert detail.run.status == RunStatus.PASSED
    assert [step.step_name for step in detail.steps] == list(PIPELINE_STEPS)
    assert all(step.status == StepStatus.PASSED for step in detail.steps)

    timeline = format_timeline(detail)
    for idx, step_name in enumerate(PIPELINE_STEPS, start=1):
        assert f"[PASS] {idx}. {step_name}" in timeline


@pytest.mark.parametrize(
    ("fail_step", "fail_mode", "expected_fragment"),
    [
        ("review_tests", "schema", "output schema check failed"),
        ("run_jenkins", "handoff", "input schema check failed"),
        ("analyze_failures", "runtime", "RuntimeError: Injected runtime failure"),
    ],
)
def test_workflow_purposeful_failure_halts_pipeline_and_points_in_timeline(
    tmp_path: Path,
    fail_step: str,
    fail_mode: str,
    expected_fragment: str,
) -> None:
    store = SqliteRunLogStore(tmp_path / "runlog.db")
    result = run_workflow(
        RunRequest(repo_ref="main"),
        store=store,
        fault=FaultInjection(step_name=fail_step, mode=fail_mode),  # type: ignore[arg-type]
    )

    assert result.status == RunStatus.FAILED
    assert result.failed_step == fail_step
    assert result.error is not None
    assert fail_step in result.error
    assert expected_fragment in result.error

    detail = store.get_run(result.run_id)
    assert detail is not None
    assert detail.run.status == RunStatus.FAILED
    assert [step.step_name for step in detail.steps] == list(PIPELINE_STEPS)

    fail_index = PIPELINE_STEPS.index(fail_step)
    for idx, step in enumerate(detail.steps):
        if idx < fail_index:
            assert step.status == StepStatus.PASSED
        elif idx == fail_index:
            assert step.status == StepStatus.FAILED
            assert step.error is not None and expected_fragment in step.error
        else:
            assert step.status == StepStatus.SKIPPED
            assert f"'{fail_step}' failed" in (step.error or "")

    timeline = format_timeline(detail)
    assert f"[FAIL] {fail_index + 1}. {fail_step}" in timeline


def test_cli_run_and_timeline_inspection(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    db_path = tmp_path / "cli.db"

    pass_code = manager_main(["--repo-ref", "v1.0", "--db", str(db_path)])
    assert pass_code == 0
    pass_out = capsys.readouterr().out
    assert "Status   : PASSED" in pass_out

    fail_code = manager_main(
        [
            "--repo-ref",
            "v1.0",
            "--fail-step",
            "review_tests",
            "--fail-mode",
            "schema",
            "--db",
            str(db_path),
        ]
    )
    assert fail_code == 1
    fail_out = capsys.readouterr().out
    assert "Status   : FAILED" in fail_out
    assert "[FAIL] 2. review_tests" in fail_out

    store = SqliteRunLogStore(db_path)
    failed_run_id = next(r.run_id for r in store.list_runs() if r.status == RunStatus.FAILED)

    inspect_code = timeline_main([failed_run_id, "--db", str(db_path)])
    assert inspect_code == 0
    inspect_out = capsys.readouterr().out
    assert f"Run ID   : {failed_run_id}" in inspect_out
    assert "[FAIL] 2. review_tests" in inspect_out


def test_cli_show_graph_and_watch_output(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    mermaid = get_workflow_mermaid()
    assert "write_tests" in mermaid
    assert "record_skipped" in mermaid

    graph_code = manager_main(["--show-graph"])
    assert graph_code == 0
    assert "graph TD;" in capsys.readouterr().out

    db_path = tmp_path / "watch.db"
    watch_code = manager_main(["--repo-ref", "main", "--watch", "--db", str(db_path)])
    assert watch_code == 0
    watch_out = capsys.readouterr().out
    assert "[#1] write_tests" in watch_out
    assert "[#5] write_report" in watch_out
    assert "Tracing  :" in watch_out


def test_placeholder_reject_exercises_langgraph_fix_loop_limit(tmp_path: Path) -> None:
    store = SqliteRunLogStore(tmp_path / "reject.db")
    result = run_workflow(
        RunRequest(repo_ref="main"),
        mode="placeholder",
        store=store,
        fault=FaultInjection(step_name="review_tests", mode="reject"),
    )
    assert result.status == RunStatus.FAILED
    assert result.failed_step == "review_tests"
    assert "2 fix loop(s)" in (result.error or "")

    detail = store.get_run(result.run_id)
    assert detail is not None
    assert [s.step_name for s in detail.steps] == [
        "write_tests",
        "review_tests",
        "write_tests",
        "review_tests",
        "write_tests",
        "review_tests",
        "run_jenkins",
        "analyze_failures",
        "write_report",
    ]
    assert all(s.status == StepStatus.SKIPPED for s in detail.steps[6:])
