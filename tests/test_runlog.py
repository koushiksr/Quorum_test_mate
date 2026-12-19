"""Tests for the SQLite run log store, timeline formatting, and timeline CLI."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest

from models.runlog import RunRecord, RunStatus, StepRecord, StepStatus
from runlog.cli import main as timeline_main
from runlog.store import SqliteRunLogStore
from runlog.timeline import format_run_list, format_timeline


def test_sqlite_store_roundtrip_and_ordering(tmp_path: Path) -> None:
    db_path = tmp_path / "nested" / "runlog.db"
    store = SqliteRunLogStore(db_path=db_path)

    t0 = datetime(2026, 12, 19, 10, 0, 0, tzinfo=UTC)
    t1 = datetime(2026, 12, 19, 10, 0, 1, tzinfo=UTC)

    store.create_run(
        RunRecord(
            run_id="run-001",
            status=RunStatus.RUNNING,
            trigger="manual",
            repo_ref="main",
            started_at=t0,
        )
    )
    store.record_step(
        StepRecord(
            run_id="run-001",
            step_order=2,
            step_name="review_tests",
            status=StepStatus.FAILED,
            input_data={"plan": "smoke"},
            output_data=None,
            model_used="strong-model",
            input_tokens=100,
            output_tokens=20,
            token_cost=0.0025,
            duration_ms=14.5,
            error="Step 'review_tests' failed: bad output",
            started_at=t0,
            finished_at=t1,
        )
    )
    store.record_step(
        StepRecord(
            run_id="run-001",
            step_order=1,
            step_name="write_tests",
            status=StepStatus.PASSED,
            input_data={"repo_ref": "main"},
            output_data={
                "handoff": {
                    "what_was_done": [{"text": "Wrote smoke test", "source": "git:main"}]
                }
            },
            model_used=None,
            duration_ms=3.2,
            started_at=t0,
            finished_at=t1,
        )
    )
    store.finish_run(
        run_id="run-001",
        status=RunStatus.FAILED,
        finished_at=t1,
        duration_ms=18.0,
        error="Step 'review_tests' failed: bad output",
    )

    detail = store.get_run("run-001")
    assert detail is not None
    assert detail.run.status == RunStatus.FAILED
    assert [step.step_name for step in detail.steps] == ["write_tests", "review_tests"]
    assert detail.steps[1].model_used == "strong-model"
    assert detail.steps[1].token_cost == pytest.approx(0.0025)

    timeline = format_timeline(detail, verbose=True)
    assert "[PASS] 1. write_tests" in timeline
    assert "[FAIL] 2. review_tests" in timeline
    assert "Usage    : 120 tokens ($0.0025)" in timeline
    assert "Wrote smoke test [source: git:main]" in timeline
    assert "error: Step 'review_tests' failed: bad output" in timeline
    assert "input :" in timeline

    json_code = timeline_main(["run-001", "--db", str(db_path), "--json"])
    assert json_code == 0

    runs = store.list_runs()
    assert len(runs) == 1
    assert "run-001" in format_run_list(runs)


def test_sqlite_in_memory_store_persists_across_operations() -> None:
    store = SqliteRunLogStore(":memory:")
    t0 = datetime(2026, 12, 19, 10, 0, 0, tzinfo=UTC)
    store.create_run(RunRecord(run_id="mem-1", status=RunStatus.RUNNING, started_at=t0))
    detail = store.get_run("mem-1")
    assert detail is not None
    assert detail.run.run_id == "mem-1"


def test_sqlite_store_missing_run_raises_on_finish_and_cli_exits_nonzero(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    db_path = tmp_path / "runlog.db"
    store = SqliteRunLogStore(db_path=db_path)

    assert store.get_run("does-not-exist") is None
    with pytest.raises(KeyError):
        store.finish_run("does-not-exist", RunStatus.PASSED, datetime.now(UTC), 1.0)

    exit_code = timeline_main(["does-not-exist", "--db", str(db_path)])
    assert exit_code == 1
    captured = capsys.readouterr()
    assert "not found" in captured.err

    list_code = timeline_main(["--list", "--db", str(db_path)])
    assert list_code == 0
    assert "No runs recorded." in capsys.readouterr().out
