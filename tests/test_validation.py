"""Tests for inter-step Pydantic schema checks and StepRunner error handling."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest
from pydantic import BaseModel, ConfigDict

from manager.retry import RetryPolicy
from manager.runner import StepRunner
from manager.validation import StepSchemaError, validate_contract
from models.runlog import RunRecord, RunStatus, StepStatus
from runlog.store import SqliteRunLogStore


class _In(BaseModel):
    model_config = ConfigDict(extra="forbid")
    value: int


class _Out(BaseModel):
    model_config = ConfigDict(extra="forbid")
    doubled: int


def test_validate_contract_reports_step_input_and_reason() -> None:
    with pytest.raises(StepSchemaError) as exc_info:
        validate_contract(
            _Out,
            {"doubled": "not-an-int"},
            step_name="demo_step",
            phase="output",
            step_input={"value": 5},
        )

    msg = str(exc_info.value)
    assert "demo_step" in msg
    assert "output schema check failed" in msg
    assert "doubled" in msg
    assert '"value": 5' in msg


def test_step_runner_fails_immediately_on_schema_error_without_retrying(tmp_path: Path) -> None:
    store = SqliteRunLogStore(tmp_path / "runlog.db")
    store.create_run(
        RunRecord(run_id="r1", status=RunStatus.RUNNING, started_at=datetime.now(UTC))
    )
    runner = StepRunner(store, retry_policy=RetryPolicy(max_attempts=3))
    attempts = 0

    def bad_output(_inp: _In) -> dict[str, object]:
        nonlocal attempts
        attempts += 1
        return {"wrong_key": 10}

    output, error = runner.execute(
        run_id="r1",
        step_order=1,
        step_name="check_step",
        input_model=_In,
        output_model=_Out,
        raw_input={"value": 4},
        fn=bad_output,
    )

    assert attempts == 1
    assert output is None
    assert error is not None
    assert "check_step" in error
    assert '"value": 4' in error
    assert "output schema check failed" in error

    detail = store.get_run("r1")
    assert detail is not None
    assert detail.steps[0].status == StepStatus.FAILED
    assert detail.steps[0].error == error


def test_step_runner_retries_transient_runtime_error_when_configured(tmp_path: Path) -> None:
    store = SqliteRunLogStore(tmp_path / "runlog.db")
    store.create_run(
        RunRecord(run_id="r2", status=RunStatus.RUNNING, started_at=datetime.now(UTC))
    )
    runner = StepRunner(store, retry_policy=RetryPolicy(max_attempts=2))
    attempts = 0

    def flaky_once(inp: _In) -> dict[str, int]:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise RuntimeError("temporary glitch")
        return {"doubled": inp.value * 2}

    output, error = runner.execute(
        run_id="r2",
        step_order=1,
        step_name="double_step",
        input_model=_In,
        output_model=_Out,
        raw_input={"value": 7},
        fn=flaky_once,
    )

    assert attempts == 2
    assert error is None
    assert output == {"doubled": 14}
