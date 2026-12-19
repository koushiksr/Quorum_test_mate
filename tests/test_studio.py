"""Tests for the LangGraph Studio graph wrapper."""

from __future__ import annotations

from pathlib import Path

from manager.studio import build_studio_graph
from manager.workflow import PIPELINE_STEPS
from models.runlog import RunStatus, StepStatus
from runlog.store import SqliteRunLogStore


def test_studio_graph_creates_and_finishes_passing_run(tmp_path: Path) -> None:
    store = SqliteRunLogStore(tmp_path / "studio.db")
    studio_graph = build_studio_graph(store=store)

    result = studio_graph.invoke({})
    run_id = result["run_id"]
    assert result["failed_step"] is None

    detail = store.get_run(run_id)
    assert detail is not None
    assert detail.run.status == RunStatus.PASSED
    assert [s.step_name for s in detail.steps] == list(PIPELINE_STEPS)
    assert all(s.status == StepStatus.PASSED for s in detail.steps)


def test_studio_graph_handles_fault_injection_and_records_failure(tmp_path: Path) -> None:
    store = SqliteRunLogStore(tmp_path / "studio_fail.db")
    studio_graph = build_studio_graph(store=store)

    result = studio_graph.invoke(
        {
            "request": {"repo_ref": "studio-test"},
            "fault": {"step_name": "review_tests", "mode": "schema"},
        }
    )
    run_id = result["run_id"]
    assert result["failed_step"] == "review_tests"

    detail = store.get_run(run_id)
    assert detail is not None
    assert detail.run.status == RunStatus.FAILED
    assert detail.steps[0].status == StepStatus.PASSED
    assert detail.steps[1].status == StepStatus.FAILED
    assert all(s.status == StepStatus.SKIPPED for s in detail.steps[2:])
