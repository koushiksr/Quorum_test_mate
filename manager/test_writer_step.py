"""Executes the Stage 2 test_writer specialist step and writes generated test files."""

from __future__ import annotations

import json
import re
import time
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import Any

from langsmith import traceable, tracing_context
from pydantic import BaseModel, ConfigDict, Field

from agents.test_writer import (
    SYSTEM_PROMPT,
    USER_PROMPT_TEMPLATE,
    GeneratedTestFile,
    TestWriterAgentInput,
    TestWriterAgentOutput,
)
from llm.base import LLMClient, LLMError, LLMRequest
from llm.config import create_llm_client
from manager.notes import load_notes
from manager.runner import StepRunner
from manager.test_writer_eval import TestWriterScorecard, evaluate_test_writer_output
from manager.tracing import build_langgraph_run_config, get_tracing_config
from models.runlog import RunRecord, RunStatus
from runlog.store import RunLogStore, SqliteRunLogStore, generate_run_id

_PLAYWRIGHT_PATTERN = re.compile(r"\b(import\s+playwright|from\s+playwright)\b", re.IGNORECASE)


class WriteTestsStepResult(BaseModel):
    """Outcome returned after running the standalone test_writer step."""

    model_config = ConfigDict(extra="forbid")

    run_id: str
    status: RunStatus
    written_files: list[str] = Field(default_factory=list)
    plan_summary: str | None = None
    model_used: str | None = None
    input_tokens: int = 0
    output_tokens: int = 0
    token_cost: float = 0.0
    duration_ms: float = 0.0
    scorecard: TestWriterScorecard | None = None
    error: str | None = None


def run_write_tests_step(
    *,
    diff_text: str,
    repo_ref: str = "HEAD",
    notes_dir: str | Path = "notes",
    notes_paths: list[str] | None = None,
    output_dir: str | Path | None = None,
    store: RunLogStore | None = None,
    llm_client: LLMClient | None = None,
    trigger: str = "manual-write-tests",
) -> WriteTestsStepResult:
    """Run the test_writer agent once, log input/output/usage in RunLogStore, and write files."""
    if not diff_text.strip():
        raise ValueError("diff_text is empty; provide a non-empty git diff.")

    run_store = store or SqliteRunLogStore()
    run_id = generate_run_id()
    started_at = datetime.now(UTC)
    t0 = time.perf_counter()

    run_store.create_run(
        RunRecord(
            run_id=run_id,
            status=RunStatus.RUNNING,
            trigger=trigger,
            repo_ref=repo_ref,
            started_at=started_at,
        )
    )

    notes_map, _ = load_notes(notes_dir=notes_dir, notes_paths=notes_paths)
    agent_input = TestWriterAgentInput(
        run_id=run_id,
        repo_ref=repo_ref,
        diff_text=diff_text,
        notes=notes_map,
    )
    usage: list[tuple[str | None, int, int, float]] = [(None, 0, 0, 0.0)]

    def _call_writer(validated_in: TestWriterAgentInput) -> dict[str, Any]:
        client = llm_client or create_llm_client(tier="strong")
        output_example = {
            "generated_files": [
                {
                    "path": "tests/test_<feature_name>.py",
                    "content": "<complete pytest module with real test functions and assertions>",
                    "target_type": "api",
                    "rationale": "<specific behavior changed in the git diff>",
                }
            ],
            "plan_summary": "<one-sentence summary of what the generated pytest tests verify>",
            "handoff": {
                "from_step": "write_tests",
                "what_was_done": [
                    {
                        "text": "<summary of generated test file(s)>",
                        "source": f"git:{validated_in.repo_ref}",
                    }
                ],
                "why": [
                    {
                        "text": "<why these tests cover the diff>",
                        "source": "notes/test_conventions.md",
                    }
                ],
                "what_is_still_open": [
                    {
                        "text": "<missing URL, auth, selector, or fixture detail>",
                        "source": "notes/app_layout.md",
                    }
                ],
            },
        }
        user_prompt = USER_PROMPT_TEMPLATE.format(
            run_id=validated_in.run_id,
            repo_ref=validated_in.repo_ref,
            notes_block=_format_notes(validated_in.notes),
            diff_text=validated_in.diff_text,
            output_example_json=json.dumps(output_example, indent=2),
        )
        response = client.generate(
            LLMRequest(
                system_prompt=SYSTEM_PROMPT,
                user_prompt=user_prompt,
                response_schema=TestWriterAgentOutput.model_json_schema(),
                temperature=0.0,
            )
        )
        usage[0] = (
            response.model_used,
            response.input_tokens,
            response.output_tokens,
            response.token_cost,
        )
        return _parse_json_object(response.content)

    runner = StepRunner(run_store)
    trace_cfg = get_tracing_config()
    run_cfg = build_langgraph_run_config(run_id, repo_ref=repo_ref, trigger=trigger)

    @traceable(name="testmate.write_tests_only", run_type="chain")
    def _execute() -> tuple[dict[str, Any] | None, str | None]:
        return runner.execute(
            run_id=run_id,
            step_order=1,
            step_name="write_tests",
            input_model=TestWriterAgentInput,
            output_model=TestWriterAgentOutput,
            raw_input=agent_input,
            fn=_call_writer,
            usage_provider=lambda: usage[0],
        )

    with tracing_context(
        project_name=trace_cfg.project,
        tags=run_cfg["tags"],
        metadata=run_cfg["metadata"],
        enabled=trace_cfg.active,
    ):
        output_dict, error = _execute()

    written_files: list[str] = []
    plan_summary: str | None = None
    scorecard: TestWriterScorecard | None = None
    if error is None and output_dict is not None:
        validated_out = TestWriterAgentOutput.model_validate(output_dict)
        scorecard = evaluate_test_writer_output(validated_out, diff_text=diff_text)
        try:
            _check_stack_policy(validated_out.generated_files)
            target_dir = Path(output_dir) if output_dir else Path(".testmate/generated") / run_id
            written_files = _write_generated_files(validated_out.generated_files, target_dir)
            plan_summary = validated_out.plan_summary
        except ValueError as exc:
            error = f"Step 'write_tests' failed: {exc}"

    total_ms = (time.perf_counter() - t0) * 1000.0
    status = RunStatus.FAILED if error else RunStatus.PASSED
    run_store.finish_run(
        run_id=run_id,
        status=status,
        finished_at=datetime.now(UTC),
        duration_ms=total_ms,
        error=error,
    )
    model_used, in_tok, out_tok, cost = usage[0]
    return WriteTestsStepResult(
        run_id=run_id,
        status=status,
        written_files=written_files,
        plan_summary=plan_summary,
        model_used=model_used,
        input_tokens=in_tok,
        output_tokens=out_tok,
        token_cost=cost,
        duration_ms=total_ms,
        scorecard=scorecard,
        error=error,
    )


def _format_notes(notes: dict[str, str]) -> str:
    if not notes:
        return "(no notes provided)"
    sections = [f"--- {name} ---\n{body.strip()}" for name, body in notes.items()]
    return "\n\n".join(sections)


def _parse_json_object(raw_text: str) -> dict[str, Any]:
    try:
        parsed = json.loads(raw_text)
    except json.JSONDecodeError as exc:
        snippet = raw_text.strip()[:200]
        raise LLMError(f"Model did not return valid JSON ({exc.msg}): {snippet}") from exc
    if not isinstance(parsed, dict):
        raise LLMError("Model returned valid JSON, but expected a top-level JSON object.")
    return parsed


def _check_stack_policy(files: list[GeneratedTestFile]) -> None:
    for item in files:
        if _PLAYWRIGHT_PATTERN.search(item.content):
            raise ValueError(
                f"Generated file '{item.path}' imports Playwright; use Selenium instead."
            )
        rel = PurePosixPath(item.path)
        if rel.is_absolute() or ".." in rel.parts or not item.path.endswith(".py"):
            raise ValueError(
                f"Unsafe generated file path '{item.path}'; must be a relative .py path."
            )


def _write_generated_files(files: list[GeneratedTestFile], target_dir: Path) -> list[str]:
    base = target_dir.resolve()
    written: list[str] = []
    for item in files:
        dest = (base / item.path).resolve()
        if base not in dest.parents:
            raise ValueError(f"Generated file path escapes output directory: '{item.path}'")
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(item.content, encoding="utf-8")
        written.append(str(dest))
    return written
