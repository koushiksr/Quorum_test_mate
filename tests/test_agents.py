"""Contract tests for all four specialist agent definitions in agents/."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from agents import (
    FailureAnalystAgentInput,
    FailureAnalystAgentOutput,
    FailureCase,
    FailureGroup,
    GeneratedTestFile,
    ReportWriterAgentInput,
    ReportWriterAgentOutput,
    ReviewIssue,
    TestReviewerAgentInput,
    TestReviewerAgentOutput,
    TestWriterAgentInput,
    TestWriterAgentOutput,
)
from models.contracts import HandoffNote, SourcedItem


def _handoff(step: str) -> HandoffNote:
    return HandoffNote(
        from_step=step,
        what_was_done=[SourcedItem(text="Completed step", source=f"step:{step}")],
        why=[SourcedItem(text="Contract verification", source="test:agents")],
    )


def test_all_four_specialist_contracts_validate_and_forbid_extra_fields() -> None:
    sample_file = GeneratedTestFile(
        path="tests/test_dispatch.py",
        content="def test_dispatch() -> None:\n    assert 200 == 200\n",
        target_type="api",
        rationale="Covers route.ts change.",
    )
    writer_in = TestWriterAgentInput(
        run_id="run-1",
        repo_ref="main",
        diff_text="diff --git a/route.ts b/route.ts",
    )
    writer_out = TestWriterAgentOutput(
        generated_files=[sample_file],
        plan_summary="Verify route behavior.",
        handoff=_handoff("write_tests"),
    )
    assert writer_in.run_id == "run-1"
    assert len(writer_out.generated_files) == 1

    reviewer_in = TestReviewerAgentInput(
        run_id="run-1",
        repo_ref="main",
        diff_text="diff --git a/route.ts b/route.ts",
        generated_files=[sample_file],
        plan_summary="Verify route behavior.",
        loop_number=1,
        handoff=_handoff("write_tests"),
    )
    reviewer_out = TestReviewerAgentOutput(
        approved=False,
        fix_list=[
            ReviewIssue(
                file_path="tests/test_dispatch.py",
                severity="blocker",
                issue="Trivial assertion",
                suggested_fix="Assert HTTP status and JSON field",
            )
        ],
        summary="Needs substantive assertions.",
        handoff=_handoff("review_tests"),
    )
    assert reviewer_in.loop_number == 1
    assert reviewer_out.approved is False

    group = FailureGroup(
        group_id="g1",
        root_cause="HTTP 500 from missing env var",
        category="environment",
        confidence="high",
        test_ids=["tests/test_dispatch.py::test_dispatch"],
        evidence="jenkins#101 line 42",
        suggested_owner="infra",
    )
    analyst_in = FailureAnalystAgentInput(
        run_id="run-1",
        build_number=101,
        environment_ok=False,
        environment_error="Install failed",
        failures=[
            FailureCase(test_id="tests/test_dispatch.py::test_dispatch", error_message="500")
        ],
        handoff=_handoff("run_jenkins"),
    )
    analyst_out = FailureAnalystAgentOutput(
        environment_ok=False,
        failure_groups=[group],
        flaky_tests=[],
        summary="Environment failure during setup.",
        handoff=_handoff("analyze_failures"),
    )
    assert analyst_in.build_number == 101
    assert analyst_out.environment_ok is False

    report_in = ReportWriterAgentInput(
        run_id="run-1",
        repo_ref="main",
        build_number=101,
        environment_ok=False,
        total_tests=1,
        failed_tests=1,
        failure_groups=[group],
        flaky_tests=[],
        analyst_summary="Environment failure during setup.",
        handoff=_handoff("analyze_failures"),
    )
    report_out = ReportWriterAgentOutput(
        html_report="<html><body><h1>Testmate Report</h1></body></html>",
        report_summary="Build #101 blocked by environment failure.",
        drilldown_json={"groups": [group.model_dump()]},
        handoff=_handoff("write_report"),
    )
    assert report_in.total_tests == 1
    assert "Testmate Report" in report_out.html_report

    with pytest.raises(ValidationError):
        TestReviewerAgentInput.model_validate({**reviewer_in.model_dump(), "loop_number": 4})

    with pytest.raises(ValidationError):
        FailureAnalystAgentOutput.model_validate({**analyst_out.model_dump(), "extra": "nope"})
