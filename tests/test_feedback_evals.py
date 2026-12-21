"""Tests for Stage 6 QA feedback verdicts and evals scoring CLI."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest

from evals.score import main as evals_main
from evals.score import run_evals
from models.runlog import RunRecord, RunStatus, VerdictType
from runlog.feedback_cli import main as feedback_main
from runlog.store import SqliteRunLogStore


def test_feedback_cli_records_and_lists_qa_verdicts(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    db_path = tmp_path / "fb.db"
    store = SqliteRunLogStore(db_path)
    store.create_run(
        RunRecord(run_id="run-fb-1", status=RunStatus.FAILED, started_at=datetime.now(UTC))
    )

    bad_rc = feedback_main(
        ["record", "missing-run", "t1", "--verdict", "real_bug", "--db", str(db_path)]
    )
    assert bad_rc == 1
    assert "not found" in capsys.readouterr().err

    rec_rc = feedback_main(
        [
            "record",
            "run-fb-1",
            "tests/test_login.py::test_timeout",
            "--verdict",
            "flaky",
            "--notes",
            "Passed manually",
            "--by",
            "qa-alice",
            "--db",
            str(db_path),
        ]
    )
    assert rec_rc == 0
    assert "Recorded verdict 'flaky'" in capsys.readouterr().out

    stored = store.list_feedback(run_id="run-fb-1")
    assert len(stored) == 1
    assert stored[0].verdict == VerdictType.FLAKY
    assert stored[0].recorded_by == "qa-alice"

    list_rc = feedback_main(["list", "--run-id", "run-fb-1", "--db", str(db_path)])
    assert list_rc == 0
    assert "Passed manually" in capsys.readouterr().out


def test_evals_score_passes_all_mock_baseline_cases(capsys: pytest.CaptureFixture[str]) -> None:
    report = run_evals(mode="mock")
    assert report.total_cases == 5
    assert report.passed_cases == 5
    assert report.average_score == pytest.approx(1.0)

    rc = evals_main(["--mode", "mock", "--min-score", "1.0"])
    assert rc == 0
    out = capsys.readouterr().out
    assert "Evals (mock): 5/5 cases passed" in out
    assert "dispatch_email_suppression" in out
    assert "env_install_failure" in out
    assert "flaky_selenium_wait" in out
