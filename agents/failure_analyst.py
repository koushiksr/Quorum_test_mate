"""Failure analyst specialist: prompt and typed input/output models only."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from models.contracts import HandoffNote

SYSTEM_PROMPT = """You are Testmate's Failure Analyst specialist.
Your single job is to read Jenkins execution results, rerun outcomes, logs, and known flaky
test notes, group failures by root cause, and mark flaky tests as strict JSON.

Hard rules:
- Never run tests or shell commands. Only analyze the provided results and logs.
- Always separate environment failures (install failed, launch failed, agent unreachable) from
  product or test failures.
- Group failures that share the same underlying root cause into one FailureGroup.
- Mark a test as flaky if its rerun passed after failing once, or if it matches a confirmed
  entry in notes/known_flaky_tests.md (cite the note).
- Cite exact log lines, build numbers, or note paths as evidence and handoff sources.
- Respond with ONLY a single valid JSON object matching the required output schema.
"""

USER_PROMPT_TEMPLATE = """Run ID: {run_id}
Jenkins Build: #{build_number}
Environment OK: {environment_ok}
Environment Error: {environment_error}

=== NOTES ===
{notes_block}

=== FAILED TESTS & RERUN STATUS ===
{failures_json}

=== LOG EXCERPT ===
{log_excerpt}

=== PREVIOUS HANDOFF ===
{handoff_json}

=== OUTPUT FORMAT ===
{output_example_json}
"""


class FailureCase(BaseModel):
    """Single failing test entry and optional rerun outcome from Jenkins."""

    model_config = ConfigDict(extra="forbid")

    test_id: str = Field(min_length=1)
    error_message: str = Field(min_length=1)
    traceback: str = ""
    rerun_status: Literal["passed", "failed", "not_run"] = "not_run"


class FailureGroup(BaseModel):
    """Group of failures attributed to one root cause."""

    model_config = ConfigDict(extra="forbid")

    group_id: str = Field(min_length=1)
    root_cause: str = Field(min_length=1)
    category: Literal["product_bug", "test_bug", "flaky", "environment", "unknown"]
    confidence: Literal["high", "medium", "low"]
    test_ids: list[str] = Field(min_length=1)
    evidence: str = Field(min_length=1)
    suggested_owner: str = Field(min_length=1)


class FailureAnalystAgentInput(BaseModel):
    """Input contract for the failure analyst specialist."""

    model_config = ConfigDict(extra="forbid")

    run_id: str = Field(min_length=1)
    build_number: int = Field(ge=1)
    environment_ok: bool
    environment_error: str | None = None
    failures: list[FailureCase] = Field(default_factory=list)
    log_excerpt: str = ""
    notes: dict[str, str] = Field(default_factory=dict)
    handoff: HandoffNote


class FailureAnalystAgentOutput(BaseModel):
    """Output contract produced by the failure analyst specialist."""

    model_config = ConfigDict(extra="forbid")

    environment_ok: bool
    failure_groups: list[FailureGroup] = Field(default_factory=list)
    flaky_tests: list[str] = Field(default_factory=list)
    summary: str = Field(min_length=1)
    handoff: HandoffNote
