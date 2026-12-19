"""Step runner that validates contracts, measures timing, and writes to RunLogStore."""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any, TypeVar

from langsmith import traceable
from pydantic import BaseModel

from manager.retry import RetryPolicy, run_with_retry
from manager.validation import StepExecutionError, StepSchemaError, validate_contract
from models.runlog import StepRecord, StepStatus
from runlog.store import RunLogStore

logger = logging.getLogger("testmate.manager")

TIn = TypeVar("TIn", bound=BaseModel)
TOut = TypeVar("TOut", bound=BaseModel)


class StepRunner:
    """Executes single workflow steps with contract validation and runlog persistence."""

    def __init__(
        self,
        store: RunLogStore,
        retry_policy: RetryPolicy | None = None,
        on_step: Callable[[StepRecord], None] | None = None,
    ) -> None:
        self.store = store
        self.retry_policy = retry_policy or RetryPolicy()
        self.on_step = on_step

    def execute(
        self,
        *,
        run_id: str,
        step_order: int,
        step_name: str,
        input_model: type[TIn],
        output_model: type[TOut],
        raw_input: dict[str, Any] | BaseModel,
        fn: Callable[[TIn], Any],
        model_used: str | None = None,
        usage_provider: Callable[[], tuple[str | None, int, int, float]] | None = None,
    ) -> tuple[dict[str, Any] | None, str | None]:
        """Validate input, run step, validate output, and persist the step outcome."""
        started_at = datetime.now(UTC)
        t0 = time.perf_counter()
        input_dict = _to_dict(raw_input)

        @traceable(
            name=f"step.{step_name}",
            run_type="chain",
            metadata={"run_id": run_id, "step_order": step_order, "step_name": step_name},
        )
        def _run_traced(payload: dict[str, Any]) -> dict[str, Any]:
            validated_in = validate_contract(
                input_model,
                payload,
                step_name=step_name,
                phase="input",
                step_input=payload,
            )
            raw_output = run_with_retry(
                lambda: fn(validated_in),
                policy=self.retry_policy,
                is_retryable=lambda exc: not isinstance(exc, StepSchemaError),
            )
            validated_out = validate_contract(
                output_model,
                raw_output,
                step_name=step_name,
                phase="output",
                step_input=payload,
            )
            return validated_out.model_dump(mode="json")

        try:
            output_dict = _run_traced(input_dict)
        except StepExecutionError as exc:
            used_model, in_tok, out_tok, cost = _read_usage(usage_provider, model_used)
            return self._record_failure(
                run_id=run_id,
                step_order=step_order,
                step_name=step_name,
                input_dict=input_dict,
                model_used=used_model,
                input_tokens=in_tok,
                output_tokens=out_tok,
                token_cost=cost,
                started_at=started_at,
                elapsed_ms=(time.perf_counter() - t0) * 1000.0,
                error_msg=str(exc),
            )
        except Exception as exc:
            used_model, in_tok, out_tok, cost = _read_usage(usage_provider, model_used)
            wrapped = StepExecutionError(
                step_name=step_name,
                step_input=input_dict,
                reason=f"{type(exc).__name__}: {exc}",
            )
            return self._record_failure(
                run_id=run_id,
                step_order=step_order,
                step_name=step_name,
                input_dict=input_dict,
                model_used=used_model,
                input_tokens=in_tok,
                output_tokens=out_tok,
                token_cost=cost,
                started_at=started_at,
                elapsed_ms=(time.perf_counter() - t0) * 1000.0,
                error_msg=str(wrapped),
            )

        used_model, in_tok, out_tok, cost = _read_usage(usage_provider, model_used)
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        record = StepRecord(
            run_id=run_id,
            step_order=step_order,
            step_name=step_name,
            status=StepStatus.PASSED,
            input_data=input_dict,
            output_data=output_dict,
            model_used=used_model,
            input_tokens=in_tok,
            output_tokens=out_tok,
            token_cost=cost,
            duration_ms=elapsed_ms,
            started_at=started_at,
            finished_at=datetime.now(UTC),
        )
        self.store.record_step(record)
        self._emit(record)
        logger.info("run=%s step=%s status=passed duration_ms=%.2f", run_id, step_name, elapsed_ms)
        return output_dict, None

    def record_skipped(self, *, run_id: str, step_order: int, step_name: str, reason: str) -> None:
        """Persist a skipped record for downstream steps after an earlier failure."""
        now = datetime.now(UTC)
        record = StepRecord(
            run_id=run_id,
            step_order=step_order,
            step_name=step_name,
            status=StepStatus.SKIPPED,
            input_data={},
            output_data=None,
            model_used=None,
            duration_ms=0.0,
            error=reason,
            started_at=now,
            finished_at=now,
        )
        self.store.record_step(record)
        self._emit(record)

    def _record_failure(
        self,
        *,
        run_id: str,
        step_order: int,
        step_name: str,
        input_dict: dict[str, Any],
        model_used: str | None,
        input_tokens: int,
        output_tokens: int,
        token_cost: float,
        started_at: datetime,
        elapsed_ms: float,
        error_msg: str,
    ) -> tuple[None, str]:
        record = StepRecord(
            run_id=run_id,
            step_order=step_order,
            step_name=step_name,
            status=StepStatus.FAILED,
            input_data=input_dict,
            output_data=None,
            model_used=model_used,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            token_cost=token_cost,
            duration_ms=elapsed_ms,
            error=error_msg,
            started_at=started_at,
            finished_at=datetime.now(UTC),
        )
        self.store.record_step(record)
        self._emit(record)
        logger.error("run=%s %s", run_id, error_msg)
        return None, error_msg

    def _emit(self, record: StepRecord) -> None:
        if self.on_step is not None:
            self.on_step(record)


def _to_dict(raw_input: dict[str, Any] | BaseModel) -> dict[str, Any]:
    if isinstance(raw_input, BaseModel):
        return raw_input.model_dump(mode="json")
    if isinstance(raw_input, dict):
        return raw_input
    return {"raw": raw_input}


def _read_usage(
    usage_provider: Callable[[], tuple[str | None, int, int, float]] | None,
    fallback_model: str | None,
) -> tuple[str | None, int, int, float]:
    if usage_provider is None:
        return fallback_model, 0, 0, 0.0
    model_used, in_tok, out_tok, cost = usage_provider()
    return model_used or fallback_model, in_tok, out_tok, cost
