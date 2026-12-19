"""Typed Pydantic contracts for inter-step handoffs and workflow steps."""

from __future__ import annotations

from typing import Any, ClassVar, Literal

from pydantic import BaseModel, ConfigDict, Field

from models.runlog import RunStatus


class SourcedItem(BaseModel):
    """Single factual statement tied to the source it came from."""

    model_config = ConfigDict(extra="forbid")

    text: str = Field(min_length=1)
    source: str = Field(min_length=1)


class HandoffNote(BaseModel):
    """Structured handoff passed between steps instead of raw chat transcripts."""

    model_config = ConfigDict(extra="forbid")

    from_step: str = Field(min_length=1)
    what_was_done: list[SourcedItem] = Field(min_length=1)
    why: list[SourcedItem] = Field(min_length=1)
    what_is_still_open: list[SourcedItem] = Field(default_factory=list)


class RunRequest(BaseModel):
    """Initial inputs required to start a Testmate workflow run."""

    model_config = ConfigDict(extra="forbid")

    repo_ref: str = Field(default="HEAD", min_length=1)
    diff_text: str = ""
    notes_paths: list[str] = Field(default_factory=list)
    trigger: str = Field(default="manual", min_length=1)


class FaultInjection(BaseModel):
    """Optional Stage 1 fault configuration to prove failure detection and reporting."""

    model_config = ConfigDict(extra="forbid")

    step_name: str = Field(min_length=1)
    mode: Literal["schema", "runtime", "handoff", "reject"] = "schema"


class TestWriterInput(BaseModel):
    """Input contract for the test writer step."""

    __test__: ClassVar[bool] = False
    model_config = ConfigDict(extra="forbid")

    run_id: str = Field(min_length=1)
    repo_ref: str = Field(min_length=1)
    diff_text: str
    notes_paths: list[str] = Field(default_factory=list)


class TestWriterOutput(BaseModel):
    """Output contract produced by the test writer step."""

    __test__: ClassVar[bool] = False
    model_config = ConfigDict(extra="forbid")

    generated_files: list[str] = Field(min_length=1)
    plan_summary: str = Field(min_length=1)
    handoff: HandoffNote


class TestReviewerInput(BaseModel):
    """Input contract for the test reviewer step."""

    __test__: ClassVar[bool] = False
    model_config = ConfigDict(extra="forbid")

    run_id: str = Field(min_length=1)
    generated_files: list[str] = Field(min_length=1)
    plan_summary: str = Field(min_length=1)
    handoff: HandoffNote


class TestReviewerOutput(BaseModel):
    """Output contract produced by the test reviewer step."""

    __test__: ClassVar[bool] = False
    model_config = ConfigDict(extra="forbid")

    approved: bool
    fix_list: list[str] = Field(default_factory=list)
    handoff: HandoffNote


class JenkinsRunInput(BaseModel):
    """Input contract for committing approved tests and running Jenkins."""

    model_config = ConfigDict(extra="forbid")

    run_id: str = Field(min_length=1)
    approved: bool
    test_files: list[str] = Field(min_length=1)
    handoff: HandoffNote


class JenkinsRunOutput(BaseModel):
    """Output contract returned from the Jenkins execution step."""

    model_config = ConfigDict(extra="forbid")

    build_number: int = Field(ge=1)
    environment_ok: bool
    environment_stage: Literal["none", "install", "launch", "agent"] = "none"
    environment_error: str | None = None
    total_tests: int = Field(ge=0)
    failed_tests: int = Field(ge=0)
    failures: list[dict[str, Any]] = Field(default_factory=list)
    test_branch: str | None = None
    commit_sha: str | None = None
    rerun_build_number: int | None = None
    flaky_from_rerun: list[str] = Field(default_factory=list)
    log_excerpt: str
    handoff: HandoffNote


class FailureAnalystInput(BaseModel):
    """Input contract for the failure analyst step."""

    model_config = ConfigDict(extra="forbid")

    run_id: str = Field(min_length=1)
    build_number: int = Field(ge=1)
    environment_ok: bool
    failed_tests: int = Field(ge=0)
    log_excerpt: str
    handoff: HandoffNote


class FailureAnalystOutput(BaseModel):
    """Output contract produced by the failure analyst step."""

    model_config = ConfigDict(extra="forbid")

    failure_groups: list[str] = Field(default_factory=list)
    flaky_tests: list[str] = Field(default_factory=list)
    handoff: HandoffNote


class ReportWriterInput(BaseModel):
    """Input contract for the report writer step."""

    model_config = ConfigDict(extra="forbid")

    run_id: str = Field(min_length=1)
    build_number: int = Field(ge=1)
    failure_groups: list[str] = Field(default_factory=list)
    flaky_tests: list[str] = Field(default_factory=list)
    handoff: HandoffNote


class ReportWriterOutput(BaseModel):
    """Output contract produced by the report writer step."""

    model_config = ConfigDict(extra="forbid")

    report_path: str = Field(min_length=1)
    summary: str = Field(min_length=1)
    handoff: HandoffNote


class PipelineResult(BaseModel):
    """Final outcome returned by the manager after a workflow run finishes."""

    model_config = ConfigDict(extra="forbid")

    run_id: str
    status: RunStatus
    failed_step: str | None = None
    error: str | None = None
    report_path: str | None = None
    duration_ms: float = 0.0
