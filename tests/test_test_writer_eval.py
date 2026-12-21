"""Tests for the deterministic Test Writer quality scorecard."""

from __future__ import annotations

from agents.test_writer import GeneratedTestFile, TestWriterAgentOutput
from manager.test_writer_eval import evaluate_test_writer_output, format_scorecard
from models.contracts import HandoffNote, SourcedItem

_SAMPLE_DIFF = (
    "diff --git a/src/app/api/admin/send-dispatch-report/route.ts "
    "b/src/app/api/admin/send-dispatch-report/route.ts\n"
    "- await sendEmail({ to: APP_CONFIG.supportEmail })\n"
    "+ console.log('Admin failure alert email suppressed')\n"
)


def _output(
    *,
    path: str = "tests/test_dispatch_report.py",
    content: str,
    target_type: str = "api",
    done_source: str = "git:17ce97b",
) -> TestWriterAgentOutput:
    return TestWriterAgentOutput(
        generated_files=[
            GeneratedTestFile(
                path=path,
                content=content,
                target_type=target_type,  # type: ignore[arg-type]
                rationale="Verify admin email suppression on dispatch failure.",
            )
        ],
        plan_summary="Check send-dispatch-report suppresses admin failure emails.",
        handoff=HandoffNote(
            from_step="write_tests",
            what_was_done=[SourcedItem(text="Drafted test", source=done_source)],
            why=[SourcedItem(text="Cover changed route", source="notes/test_conventions.md")],
        ),
    )


def test_scorecard_passes_strong_diff_grounded_api_test() -> None:
    good = _output(
        content=(
            "import os\n"
            "import requests\n\n"
            "def test_send_dispatch_report_suppresses_admin_email() -> None:\n"
            "    base = os.getenv('APP_BASE_URL', 'http://localhost:3000')\n"
            "    resp = requests.post(f'{base}/api/admin/send-dispatch-report', json={})\n"
            "    assert resp.status_code == 200\n"
            "    assert resp.json().get('admin_email_sent') is False\n"
        )
    )
    scorecard = evaluate_test_writer_output(good, diff_text=_SAMPLE_DIFF)
    assert scorecard.passed_count == 10
    assert scorecard.total_count == 10
    assert "10/10 passed" in format_scorecard(scorecard)


def test_scorecard_flags_trivial_assert_and_placeholder_source() -> None:
    weak = _output(
        path="tests/test_example.py",
        content="def test_example() -> None:\n    assert True\n",
        target_type="web",
        done_source="<git:ref>",
    )
    scorecard = evaluate_test_writer_output(weak, diff_text=_SAMPLE_DIFF)
    results = {c.name: c.passed for c in scorecard.checks}
    assert results["has_test_functions"] is False
    assert results["has_real_assertions"] is False
    assert results["stack_matches_target"] is False
    assert results["handoff_sourced"] is False


def test_scorecard_flags_syntax_playwright_and_subprocess() -> None:
    broken = _output(
        content="def test_bad( -> None:\n    import playwright\n",
    )
    s1 = {
        c.name: c.passed
        for c in evaluate_test_writer_output(broken, diff_text=_SAMPLE_DIFF).checks
    }
    assert s1["valid_python_syntax"] is False
    assert s1["no_playwright"] is False

    runner_use = _output(
        content=(
            "import subprocess\n"
            "def test_run() -> None:\n"
            "    assert subprocess.call(['pytest']) == 0\n"
        ),
    )
    s2 = {
        c.name: c.passed
        for c in evaluate_test_writer_output(runner_use, diff_text=_SAMPLE_DIFF).checks
    }
    assert s2["no_test_runner_calls"] is False
