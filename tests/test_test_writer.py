"""Tests for live LangGraph orchestration of all four specialists and the fix loop."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from llm.base import LLMRequest, LLMResponse, LLMToolTurn
from manager.agent_steps import AgentRuntime
from manager.notes import load_notes
from manager.workflow import run_workflow
from manager.write_tests_cli import main as write_tests_main
from models.contracts import RunRequest
from models.runlog import RunStatus, StepStatus
from runlog.store import SqliteRunLogStore


class _SeqLLM:
    def __init__(self, responses: list[str], model_used: str = "fake-model") -> None:
        self.responses = list(responses)
        self.model_used = model_used
        self.requests: list[LLMRequest] = []

    def generate(self, request: LLMRequest) -> LLMResponse:
        self.requests.append(request)
        if not self.responses:
            raise AssertionError("Unexpected extra LLM call")
        return LLMResponse(
            content=self.responses.pop(0),
            model_used=self.model_used,
            input_tokens=200,
            output_tokens=100,
            token_cost=0.001,
        )

    def generate_with_tools(
        self,
        *,
        messages: list[dict[str, object]],
        tools: list[dict[str, object]],
        temperature: float = 0.0,
    ) -> LLMToolTurn:
        del messages, tools, temperature
        raise NotImplementedError("Single-shot test double does not support tools.")


def _writer_json(
    *,
    path: str = "tests/test_dispatch_report.py",
    content: str = (
        "import os\nimport requests\n\n"
        "def test_send_dispatch_report_suppresses_admin_email() -> None:\n"
        "    url = os.getenv('APP_BASE_URL', 'http://localhost:3000')\n"
        "    resp = requests.post(f'{url}/api/admin/send-dispatch-report', json={})\n"
        "    assert resp.status_code == 200\n"
    ),
) -> str:
    return json.dumps(
        {
            "generated_files": [
                {
                    "path": path,
                    "content": content,
                    "target_type": "api",
                    "rationale": "Verify admin email suppression on dispatch failure.",
                }
            ],
            "plan_summary": "Check send-dispatch-report suppresses admin failure emails.",
            "handoff": {
                "from_step": "write_tests",
                "what_was_done": [
                    {"text": "Generated 1 pytest module", "source": "git:17ce97b"}
                ],
                "why": [
                    {"text": "Follow pytest conventions", "source": "notes/test_conventions.md"}
                ],
                "what_is_still_open": [
                    {"text": "Confirm staging base URL", "source": "notes/app_layout.md"}
                ],
            },
        }
    )


def _reviewer_json(*, approved: bool, issue: str = "Needs stronger assertions") -> str:
    fix_list = (
        []
        if approved
        else [
            {
                "file_path": "tests/test_dispatch_report.py",
                "severity": "blocker",
                "issue": issue,
                "suggested_fix": "Assert status code and response body.",
            }
        ]
    )
    return json.dumps(
        {
            "approved": approved,
            "fix_list": fix_list,
            "summary": "Looks good." if approved else issue,
            "handoff": {
                "from_step": "review_tests",
                "what_was_done": [
                    {"text": "Reviewed generated pytest files", "source": "review:loop"}
                ],
                "why": [
                    {"text": "Enforce repo conventions", "source": "notes/test_conventions.md"}
                ],
                "what_is_still_open": [],
            },
        }
    )


def _analyst_json() -> str:
    return json.dumps(
        {
            "environment_ok": True,
            "failure_groups": [],
            "flaky_tests": [],
            "summary": "0 failures in Jenkins build #101.",
            "handoff": {
                "from_step": "analyze_failures",
                "what_was_done": [
                    {"text": "Analyzed build #101", "source": "jenkins:#101"}
                ],
                "why": [
                    {"text": "Check flaky test history", "source": "notes/known_flaky_tests.md"}
                ],
                "what_is_still_open": [],
            },
        }
    )


def _report_json() -> str:
    return json.dumps(
        {
            "report_summary": "Build #101 passed with 0 failures.",
            "recommended_actions": ["No action needed."],
            "handoff": {
                "from_step": "write_report",
                "what_was_done": [
                    {"text": "Generated HTML and JSON report", "source": "step:analyze_failures"}
                ],
                "why": [
                    {"text": "Provide QA summary", "source": "step:write_report"}
                ],
                "what_is_still_open": [],
            },
        }
    )


_DIFF = (
    "diff --git a/src/app/api/admin/send-dispatch-report/route.ts "
    "b/src/app/api/admin/send-dispatch-report/route.ts\n"
    "- await sendEmail({ to: APP_CONFIG.supportEmail })\n"
    "+ console.log('Admin failure alert email suppressed')\n"
)


def test_load_notes_reads_repo_markdown_notes() -> None:
    notes_map, paths = load_notes("notes")
    assert len(paths) >= 4
    assert "notes/test_conventions.md" in notes_map
    assert "Selenium" in notes_map["notes/test_conventions.md"]
    assert "Playwright" in notes_map["notes/test_conventions.md"]


def test_live_langgraph_fix_loop_recovers_and_runs_all_four_specialists(tmp_path: Path) -> None:
    store = SqliteRunLogStore(tmp_path / "live.db")
    strong = _SeqLLM(
        [
            # Attempt 1: weak assert True (deterministic guardrail must reject even if LLM approves)
            _writer_json(
                path="tests/test_example.py",
                content="def test_example() -> None:\n    assert True\n",
            ),
            _reviewer_json(approved=True),
            # Fix loop 1: strong real API test -> approved!
            _writer_json(),
            _reviewer_json(approved=True),
            # Analyst (strong tier)
            _analyst_json(),
        ],
        model_used="fake-strong",
    )
    cheap = _SeqLLM([_report_json()], model_used="fake-cheap")
    runtime = AgentRuntime(
        strong_client=strong,
        cheap_client=cheap,
        generated_dir=tmp_path / "gen",
        reports_dir=tmp_path / "reports",
        notes_dir=Path("notes"),
        agent_strategy="single_shot",
    )

    result = run_workflow(
        RunRequest(repo_ref="koushiksr/ai_job_bot@17ce97b", diff_text=_DIFF),
        mode="live",
        store=store,
        runtime=runtime,
    )

    assert result.status == RunStatus.PASSED
    assert len(strong.requests) == 5
    assert len(cheap.requests) == 1
    assert "has_real_assertions" in strong.requests[2].user_prompt
    assert runtime.report_path is not None and Path(runtime.report_path).exists()
    assert runtime.drilldown_path is not None and Path(runtime.drilldown_path).exists()

    detail = store.get_run(result.run_id)
    assert detail is not None
    assert [s.step_name for s in detail.steps] == [
        "write_tests",
        "review_tests",
        "write_tests",
        "review_tests",
        "run_jenkins",
        "analyze_failures",
        "write_report",
    ]
    assert detail.steps[1].output_data is not None
    assert detail.steps[1].output_data["approved"] is False
    assert detail.steps[6].model_used == "fake-cheap"


def test_live_workflow_stops_after_max_two_fix_loops(tmp_path: Path) -> None:
    store = SqliteRunLogStore(tmp_path / "loop_cap.db")
    strong = _SeqLLM(
        [
            _writer_json(),
            _reviewer_json(approved=False, issue="Fix 1"),
            _writer_json(),
            _reviewer_json(approved=False, issue="Fix 2"),
            _writer_json(),
            _reviewer_json(approved=False, issue="Still broken"),
        ],
        model_used="fake-strong",
    )
    runtime = AgentRuntime(
        strong_client=strong,
        cheap_client=_SeqLLM([], model_used="fake-cheap"),
        generated_dir=tmp_path / "gen",
        reports_dir=tmp_path / "reports",
        agent_strategy="single_shot",
    )

    result = run_workflow(
        RunRequest(repo_ref="main", diff_text=_DIFF),
        mode="live",
        store=store,
        runtime=runtime,
    )

    assert result.status == RunStatus.FAILED
    assert result.failed_step == "review_tests"
    assert "2 fix loop(s)" in (result.error or "")

    detail = store.get_run(result.run_id)
    assert detail is not None
    assert [s.step_name for s in detail.steps] == [
        "write_tests",
        "review_tests",
        "write_tests",
        "review_tests",
        "write_tests",
        "review_tests",
        "run_jenkins",
        "analyze_failures",
        "write_report",
    ]
    assert all(s.status == StepStatus.SKIPPED for s in detail.steps[6:])


def test_live_workflow_rejects_bad_schema_and_playwright(tmp_path: Path) -> None:
    store = SqliteRunLogStore(tmp_path / "fail.db")

    bad_json = run_workflow(
        RunRequest(repo_ref="main", diff_text=_DIFF),
        mode="live",
        store=store,
        runtime=AgentRuntime(
            strong_client=_SeqLLM(["not valid json"]),
            generated_dir=tmp_path / "a",
            agent_strategy="single_shot",
        ),
        stop_after="write_tests",
    )
    assert bad_json.status == RunStatus.FAILED
    assert bad_json.error is not None and "valid JSON" in bad_json.error

    playwright_run = run_workflow(
        RunRequest(repo_ref="main", diff_text=_DIFF),
        mode="live",
        store=store,
        runtime=AgentRuntime(
            strong_client=_SeqLLM(
                [_writer_json(content="from playwright.sync_api import sync_playwright\n")]
            ),
            generated_dir=tmp_path / "b",
            agent_strategy="single_shot",
        ),
        stop_after="write_tests",
    )
    assert playwright_run.status == RunStatus.FAILED
    assert playwright_run.error is not None and "Playwright" in playwright_run.error


def test_human_approval_callback_blocks_jenkins_when_rejected(tmp_path: Path) -> None:
    store = SqliteRunLogStore(tmp_path / "approval.db")
    result = run_workflow(
        RunRequest(repo_ref="main"),
        mode="placeholder",
        store=store,
        approval_callback=lambda _state: False,
    )
    assert result.status == RunStatus.FAILED
    assert result.failed_step == "review_tests"
    assert "human reviewer rejected" in (result.error or "")


def test_write_tests_cli_runs_through_langgraph_on_diff_file(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    diff_file = tmp_path / "change.diff"
    diff_file.write_text(_DIFF, encoding="utf-8")
    db_path = tmp_path / "cli.db"
    out_dir = tmp_path / "gen"

    monkeypatch.setattr(
        "manager.agent_steps.create_llm_client",
        lambda tier="strong": _SeqLLM([_writer_json()], model_used="fake-strong"),
    )

    code = write_tests_main(
        [
            "--diff-file",
            str(diff_file),
            "--repo-ref",
            "test-ref",
            "--out-dir",
            str(out_dir),
            "--db",
            str(db_path),
        ]
    )
    assert code == 0
    out = capsys.readouterr().out
    assert "[PASS] 1. write_tests" in out
    assert "model=fake-strong" in out
    assert "Test Writer Scorecard: 10/10 passed" in out
