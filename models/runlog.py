"""Run log record models shared across storage backends and the timeline CLI."""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class RunStatus(StrEnum):
    """Lifecycle status of a complete Testmate run."""

    RUNNING = "running"
    PASSED = "passed"
    FAILED = "failed"


class StepStatus(StrEnum):
    """Lifecycle status of a single workflow step inside a run."""

    PENDING = "pending"
    RUNNING = "running"
    PASSED = "passed"
    FAILED = "failed"
    SKIPPED = "skipped"


class VerdictType(StrEnum):
    """QA team verdict recorded on a reported failure (Stage 6)."""

    REAL_BUG = "real_bug"
    FLAKY = "flaky"
    WRONG_DIAGNOSIS = "wrong_diagnosis"


class FeedbackRecord(BaseModel):
    """Human QA verdict attached to a run and failing test ID."""

    model_config = ConfigDict(extra="forbid")

    run_id: str = Field(min_length=1)
    test_id: str = Field(min_length=1)
    verdict: VerdictType
    notes: str = ""
    recorded_by: str = Field(default="qa", min_length=1)
    recorded_at: datetime


class StepRecord(BaseModel):
    """Recorded execution details for one step under a run ID."""

    model_config = ConfigDict(extra="forbid")

    run_id: str = Field(min_length=1)
    step_order: int = Field(ge=1)
    step_name: str = Field(min_length=1)
    status: StepStatus
    input_data: dict[str, Any] = Field(default_factory=dict)
    output_data: dict[str, Any] | None = None
    model_used: str | None = None
    input_tokens: int = Field(default=0, ge=0)
    output_tokens: int = Field(default=0, ge=0)
    token_cost: float = Field(default=0.0, ge=0.0)
    duration_ms: float = Field(default=0.0, ge=0.0)
    error: str | None = None
    started_at: datetime
    finished_at: datetime | None = None


class RunRecord(BaseModel):
    """Top-level metadata, categorization tags, and outcome for one Testmate run."""

    model_config = ConfigDict(extra="forbid")

    run_id: str = Field(min_length=1)
    status: RunStatus
    trigger: str = "manual"
    repo_ref: str = "HEAD"
    product_id: str = ""
    tags: list[str] = Field(default_factory=list)
    tests_repo: str = ""
    pushed_branch: str = ""
    pr_url: str = ""
    started_at: datetime
    finished_at: datetime | None = None
    duration_ms: float = Field(default=0.0, ge=0.0)
    error: str | None = None


class RunDetail(BaseModel):
    """Full run record together with its ordered step records."""

    model_config = ConfigDict(extra="forbid")

    run: RunRecord
    steps: list[StepRecord] = Field(default_factory=list)
