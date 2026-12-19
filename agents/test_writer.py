"""Test writer specialist: prompt and typed input/output models only."""

from __future__ import annotations

from typing import ClassVar, Literal

from pydantic import BaseModel, ConfigDict, Field

from models.contracts import HandoffNote

SYSTEM_PROMPT = """You are Testmate's Test Writer specialist.
Your single job is to read a git diff and repository Markdown notes, then produce
pytest test files and a concise test plan as strict JSON.

Hard rules:
- Never instruct anyone to run shell commands or claim you executed tests. Only produce test files.
- Use pytest as the runner.
- Use pywinauto (backend="uia") for the Windows desktop app.
- Use Selenium (WebDriverWait) for web pages. NEVER use Playwright.
- Follow the conventions in the provided notes.
- Do not invent UI selectors, AutomationIds, or undocumented API fields. Put missing details
  in handoff.what_is_still_open with their source.
- Respond with ONLY a single valid JSON object matching the required output schema.
  Do not wrap the JSON in markdown fences or include extra commentary.
"""

USER_PROMPT_TEMPLATE = """Run ID: {run_id}
Repo Ref: {repo_ref}
Attempt: {attempt_number}

=== NOTES ===
{notes_block}

=== REVIEWER FIX LIST (empty on first attempt) ===
{fix_feedback_block}

=== GIT DIFF ===
{diff_text}

=== OUTPUT FORMAT (replace every <...> placeholder with real Python pytest code) ===
{output_example_json}
"""


class GeneratedTestFile(BaseModel):
    """Single pytest file produced by the test writer agent."""

    model_config = ConfigDict(extra="forbid")

    path: str = Field(min_length=1)
    content: str = Field(min_length=1)
    target_type: Literal["desktop", "web", "unit", "api"]
    rationale: str = Field(min_length=1)


class TestWriterAgentInput(BaseModel):
    """Input contract for the test writer specialist."""

    __test__: ClassVar[bool] = False
    model_config = ConfigDict(extra="forbid")

    run_id: str = Field(min_length=1)
    repo_ref: str = Field(min_length=1)
    diff_text: str = Field(min_length=1)
    notes: dict[str, str] = Field(default_factory=dict)
    attempt_number: int = Field(default=1, ge=1, le=3)
    fix_list: list[str] = Field(default_factory=list)
    previous_handoff: HandoffNote | None = None


class TestWriterAgentOutput(BaseModel):
    """Output contract produced by the test writer specialist."""

    __test__: ClassVar[bool] = False
    model_config = ConfigDict(extra="forbid")

    generated_files: list[GeneratedTestFile] = Field(min_length=1)
    plan_summary: str = Field(min_length=1)
    handoff: HandoffNote
