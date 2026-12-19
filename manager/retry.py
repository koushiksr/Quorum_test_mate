"""Retry policies for workflow step execution."""

from __future__ import annotations

from collections.abc import Callable
from typing import TypeVar

from pydantic import BaseModel, ConfigDict, Field

T = TypeVar("T")


class RetryPolicy(BaseModel):
    """Defines bounded retry rules for manager-controlled step execution."""

    model_config = ConfigDict(extra="forbid")

    max_attempts: int = Field(default=1, ge=1)
    max_review_loops: int = Field(default=2, ge=0)


def run_with_retry(
    fn: Callable[[], T],
    *,
    policy: RetryPolicy,
    is_retryable: Callable[[Exception], bool],
) -> T:
    """Run fn up to policy.max_attempts; never retry non-retryable errors."""
    last_exc: Exception | None = None
    for attempt in range(1, policy.max_attempts + 1):
        try:
            return fn()
        except Exception as exc:
            last_exc = exc
            if attempt >= policy.max_attempts or not is_retryable(exc):
                raise
    assert last_exc is not None
    raise last_exc
