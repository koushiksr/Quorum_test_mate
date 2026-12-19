"""Tests for Stage 2 notes loader, test_writer specialist step, and CLI."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from llm.base import LLMRequest, LLMResponse
from manager.notes import load_notes
from manager.test_writer_step import run_write_tests_step
from manager.write_tests_cli import main as write_tests_main
from models.runlog import RunStatus, StepStatus
from runlog.store import SqliteRunLogStore


class _FakeLLM:
    def __init__(self, content: str, model_used: str = "fake-strong") -> None:
        self.content = content
        self.model_used = model_used
        self.requests: list[LLMRequest] = []

    def generate(self, request: LLMRequest) -> LLMResponse:
        self.requests.append(request)
        return LLMResponse(
            content=self.content,
            model_used=self.model_used,
            input_tokens=400,
            output_tokens=200,
            token_cost=0.0024,
        )


def _valid_writer_payload(
    *,
    path: str = "tests/test_dispatch_report.py",
    content: str = "def test_admin_email_suppressed() -> None:\n    assert True\n",
) -> str:
    return json.dumps(
        {
            "generated_files": [
                {
                    "path": path,
                    "content": content,
                    "target_type": "api",
                    "rationale": "Verify admin failure email suppression from diff.",
                }
            ],
            "plan_summary": "Cover admin email suppression policy.",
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


def test_load_notes_reads_repo_markdown_notes() -> None:
    notes_map, paths = load_notes("notes")
    assert len(paths) >= 4
    assert "notes/test_conventions.md" in notes_map
    assert "Selenium" in notes_map["notes/test_conventions.md"]
    assert "Playwright" in notes_map["notes/test_conventions.md"]


def test_run_write_tests_step_writes_files_and_logs_usage(tmp_path: Path) -> None:
    store = SqliteRunLogStore(tmp_path / "runlog.db")
    out_dir = tmp_path / "generated"
    fake_llm = _FakeLLM(_valid_writer_payload())

    result = run_write_tests_step(
        diff_text="diff --git a/route.ts b/route.ts\n-sendEmail()\n",
        repo_ref="koushiksr/ai_job_bot@17ce97b",
        notes_dir="notes",
        output_dir=out_dir,
        store=store,
        llm_client=fake_llm,
    )

    assert result.status == RunStatus.PASSED
    assert result.model_used == "fake-strong"
    assert result.input_tokens == 400
    assert result.output_tokens == 200
    assert result.token_cost == pytest.approx(0.0024)
    assert len(result.written_files) == 1
    written = Path(result.written_files[0])
    assert written.exists()
    assert "test_admin_email_suppressed" in written.read_text(encoding="utf-8")

    detail = store.get_run(result.run_id)
    assert detail is not None
    assert detail.run.status == RunStatus.PASSED
    step = detail.steps[0]
    assert step.status == StepStatus.PASSED
    assert step.model_used == "fake-strong"
    assert step.token_cost == pytest.approx(0.0024)
    assert "route.ts" in step.input_data["diff_text"]
    assert step.output_data is not None
    assert len(fake_llm.requests) == 1
    assert "NEVER use Playwright" in fake_llm.requests[0].system_prompt


def test_run_write_tests_step_rejects_bad_schema_and_playwright(tmp_path: Path) -> None:
    store = SqliteRunLogStore(tmp_path / "fail.db")

    bad_json = run_write_tests_step(
        diff_text="diff --git a/a.py b/a.py",
        output_dir=tmp_path / "out1",
        store=store,
        llm_client=_FakeLLM("not valid json"),
    )
    assert bad_json.status == RunStatus.FAILED
    assert bad_json.error is not None and "valid JSON" in bad_json.error

    playwright_run = run_write_tests_step(
        diff_text="diff --git a/a.py b/a.py",
        output_dir=tmp_path / "out2",
        store=store,
        llm_client=_FakeLLM(
            _valid_writer_payload(content="from playwright.sync_api import sync_playwright\n")
        ),
    )
    assert playwright_run.status == RunStatus.FAILED
    assert playwright_run.error is not None and "Playwright" in playwright_run.error

    escape_run = run_write_tests_step(
        diff_text="diff --git a/a.py b/a.py",
        output_dir=tmp_path / "out3",
        store=store,
        llm_client=_FakeLLM(_valid_writer_payload(path="../outside.py")),
    )
    assert escape_run.status == RunStatus.FAILED
    assert escape_run.error is not None and "Unsafe generated file path" in escape_run.error


def test_write_tests_cli_runs_on_diff_file(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    diff_file = tmp_path / "change.diff"
    diff_file.write_text("diff --git a/app.py b/app.py\n+x = 1\n", encoding="utf-8")
    db_path = tmp_path / "cli.db"
    out_dir = tmp_path / "gen"

    monkeypatch.setattr(
        "manager.test_writer_step.create_llm_client",
        lambda tier="strong": _FakeLLM(_valid_writer_payload()),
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
    assert "test_dispatch_report.py" in out
