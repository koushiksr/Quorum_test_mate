"""Inter-step Pydantic schema validation and structured failure errors."""

from __future__ import annotations

import json
from typing import Any, Literal, TypeVar

from pydantic import BaseModel, ValidationError

TModel = TypeVar("TModel", bound=BaseModel)


class StepExecutionError(Exception):
    """Error raised when a workflow step fails, naming step, input, and cause."""

    def __init__(self, *, step_name: str, step_input: Any, reason: str) -> None:
        self.step_name = step_name
        self.step_input = step_input
        self.reason = reason
        self.input_summary = summarize_payload(step_input)
        message = (
            f"Step '{step_name}' failed: {reason} "
            f"(input: {self.input_summary})"
        )
        super().__init__(message)


class StepSchemaError(StepExecutionError):
    """Raised immediately when step input or output violates its Pydantic contract."""

    def __init__(
        self,
        *,
        step_name: str,
        phase: Literal["input", "output"],
        step_input: Any,
        reason: str,
    ) -> None:
        self.phase = phase
        super().__init__(
            step_name=step_name,
            step_input=step_input,
            reason=f"{phase} schema check failed: {reason}",
        )


def validate_contract(
    model_cls: type[TModel],
    data: Any,
    *,
    step_name: str,
    phase: Literal["input", "output"],
    step_input: Any,
) -> TModel:
    """Validate raw data against a Pydantic model or raise StepSchemaError immediately."""
    try:
        return model_cls.model_validate(data)
    except ValidationError as exc:
        raise StepSchemaError(
            step_name=step_name,
            phase=phase,
            step_input=step_input,
            reason=_format_validation_error(exc),
        ) from exc
    except (TypeError, ValueError) as exc:
        raise StepSchemaError(
            step_name=step_name,
            phase=phase,
            step_input=step_input,
            reason=str(exc),
        ) from exc


def summarize_payload(payload: Any, max_len: int = 240) -> str:
    """Format a compact single-line summary of step input for error reporting."""
    try:
        rendered = json.dumps(payload, default=str, ensure_ascii=True)
    except Exception:
        rendered = repr(payload)
    if len(rendered) <= max_len:
        return rendered
    return f"{rendered[: max_len - 3]}..."


def _format_validation_error(exc: ValidationError) -> str:
    parts: list[str] = []
    for err in exc.errors():
        loc = ".".join(str(segment) for segment in err.get("loc", ())) or "<root>"
        msg = err.get("msg", "invalid value")
        parts.append(f"{loc}: {msg}")
    return "; ".join(parts)
