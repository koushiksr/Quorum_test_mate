"""Test reviewer specialist: prompt and typed input/output models only."""

from __future__ import annotations

from typing import ClassVar, Literal

from pydantic import BaseModel, ConfigDict, Field

from agents.test_writer import GeneratedTestFile
from models.contracts import HandoffNote

SYSTEM_PROMPT = """You are Testmate's Test Reviewer specialist.
Your single job is to review pytest files and a test plan written from a git diff and notes,
then either approve them or return a concise, actionable fix list as strict JSON.

Hard rules:
- Never execute tests or ask anyone to run shell commands. Only review the provided files.
- Verify pytest is used, pywinauto is used for Windows desktop UI, and Selenium is used for web UI.
- Reject immediately if Playwright is imported or referenced anywhere.
- Reject syntax errors, placeholder code (like test_example or assert True), unfilled <...>
  placeholders, hardcoded secrets, subprocess/os.system runner calls, or invented selectors.
- Set approved=true ONLY when there are no blocker issues in fix_list.
- Every handoff statement must cite its source.
- Respond with ONLY a single valid JSON object matching the required output schema.
"""

USER_PROMPT_TEMPLATE = """Run ID: {run_id}
Repo Ref: {repo_ref}
Review Loop: {loop_number} of 3 (initial review + up to 2 fix loops)

=== NOTES ===
{notes_block}

=== GIT DIFF ===
{diff_text}

=== TEST PLAN ===
{plan_summary}

=== GENERATED FILES ===
{files_block}

=== PREVIOUS HANDOFF ===
{handoff_json}

=== OUTPUT FORMAT ===
{output_example_json}
"""


class ReviewIssue(BaseModel):
    """Single actionable issue returned by the test reviewer."""

    model_config = ConfigDict(extra="forbid")

    file_path: str = Field(min_length=1)
    severity: Literal["blocker", "warning"]
    issue: str = Field(min_length=1)
    suggested_fix: str = Field(min_length=1)


class TestReviewerAgentInput(BaseModel):
    """Input contract for the test reviewer specialist."""

    __test__: ClassVar[bool] = False
    model_config = ConfigDict(extra="forbid")

    run_id: str = Field(min_length=1)
    repo_ref: str = Field(min_length=1)
    diff_text: str = Field(min_length=1)
    generated_files: list[GeneratedTestFile] = Field(min_length=1)
    plan_summary: str = Field(min_length=1)
    notes: dict[str, str] = Field(default_factory=dict)
    loop_number: int = Field(default=1, ge=1, le=3)
    handoff: HandoffNote


class TestReviewerAgentOutput(BaseModel):
    """Output contract produced by the test reviewer specialist."""

    __test__: ClassVar[bool] = False
    model_config = ConfigDict(extra="forbid")

    approved: bool
    fix_list: list[ReviewIssue] = Field(default_factory=list)
    summary: str = Field(min_length=1)
    handoff: HandoffNote
