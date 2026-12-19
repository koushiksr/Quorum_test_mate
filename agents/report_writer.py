"""Report writer specialist: prompt and typed input/output models only."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from agents.failure_analyst import FailureGroup
from models.contracts import HandoffNote

SYSTEM_PROMPT = """You are Testmate's Report Writer specialist.
Your single job is to turn Failure Analyst output into a compact, readable HTML report for
the manual QA team plus a deeper JSON drill-down object as strict JSON.

Hard rules:
- Never invent failures, test counts, root causes, or links absent from the input.
- Keep html_report self-contained (clean inline CSS, no external scripts or CDN links) and
  easy for manual QA to scan in under 30 seconds: overall status, environment check,
  grouped root causes, flaky tests, and recommended next actions.
- Highlight environment failures clearly so QA does not file false product bugs when
  installation or app launch failed.
- Escape untrusted text safely when rendering HTML.
- Include deeper per-group details inside drilldown_json.
- Respond with ONLY a single valid JSON object matching the required output schema.
"""

USER_PROMPT_TEMPLATE = """Run ID: {run_id}
Repo Ref: {repo_ref}
Jenkins Build: #{build_number}
Environment OK: {environment_ok}
Totals: {total_tests} total, {failed_tests} failed

=== ANALYST SUMMARY ===
{analyst_summary}

=== FAILURE GROUPS ===
{failure_groups_json}

=== FLAKY TESTS ===
{flaky_tests_json}

=== PREVIOUS HANDOFF ===
{handoff_json}

=== OUTPUT FORMAT ===
{output_example_json}
"""


class ReportWriterAgentInput(BaseModel):
    """Input contract for the report writer specialist."""

    model_config = ConfigDict(extra="forbid")

    run_id: str = Field(min_length=1)
    repo_ref: str = Field(min_length=1)
    build_number: int = Field(ge=1)
    environment_ok: bool
    total_tests: int = Field(ge=0)
    failed_tests: int = Field(ge=0)
    failure_groups: list[FailureGroup] = Field(default_factory=list)
    flaky_tests: list[str] = Field(default_factory=list)
    analyst_summary: str = Field(min_length=1)
    handoff: HandoffNote


class ReportWriterAgentOutput(BaseModel):
    """Output contract produced by the report writer specialist."""

    model_config = ConfigDict(extra="forbid")

    html_report: str = Field(min_length=1)
    report_summary: str = Field(min_length=1)
    drilldown_json: dict[str, Any] = Field(default_factory=dict)
    handoff: HandoffNote
