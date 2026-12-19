"""Live LangGraph step handlers binding all four specialist agents via one LLM helper."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any

from pydantic import BaseModel

from agents.failure_analyst import (
    SYSTEM_PROMPT as ANALYST_SYSTEM_PROMPT,
)
from agents.failure_analyst import (
    USER_PROMPT_TEMPLATE as ANALYST_USER_TEMPLATE,
)
from agents.failure_analyst import (
    FailureAnalystAgentInput,
    FailureAnalystAgentOutput,
    FailureCase,
)
from agents.report_writer import (
    SYSTEM_PROMPT as REPORT_SYSTEM_PROMPT,
)
from agents.report_writer import (
    USER_PROMPT_TEMPLATE as REPORT_USER_TEMPLATE,
)
from agents.report_writer import (
    ReportWriterAgentInput,
    ReportWriterAgentOutput,
)
from agents.test_reviewer import (
    SYSTEM_PROMPT as REVIEWER_SYSTEM_PROMPT,
)
from agents.test_reviewer import (
    USER_PROMPT_TEMPLATE as REVIEWER_USER_TEMPLATE,
)
from agents.test_reviewer import (
    ReviewIssue,
    TestReviewerAgentInput,
    TestReviewerAgentOutput,
)
from agents.test_writer import (
    SYSTEM_PROMPT as WRITER_SYSTEM_PROMPT,
)
from agents.test_writer import (
    USER_PROMPT_TEMPLATE as WRITER_USER_TEMPLATE,
)
from agents.test_writer import (
    GeneratedTestFile,
    TestWriterAgentInput,
    TestWriterAgentOutput,
)
from jenkins.client import JenkinsClient, get_jenkins_config
from jenkins.git_commit import commit_tests_to_branch
from llm.base import LLMClient, LLMError, LLMRequest, ModelTier
from llm.config import create_llm_client
from manager.steps import placeholder_run_jenkins
from manager.test_writer_eval import evaluate_test_writer_output
from models.contracts import JenkinsRunInput

_PLAYWRIGHT_PATTERN = re.compile(r"\b(import\s+playwright|from\s+playwright)\b", re.IGNORECASE)
_HARD_BLOCKER_CHECKS = frozenset(
    {
        "valid_python_syntax",
        "has_test_functions",
        "has_real_assertions",
        "no_playwright",
        "no_test_runner_calls",
        "stack_matches_target",
        "diff_grounded",
        "handoff_sourced",
    }
)


@dataclass
class AgentRuntime:
    """Holds injectable LLM clients (by tier), output paths, and per-step usage."""

    strong_client: LLMClient | None = None
    cheap_client: LLMClient | None = None
    jenkins_client: JenkinsClient | None = None
    commit_repo_dir: Path | None = None
    push_branch: bool = False
    generated_dir: Path | None = None
    reports_dir: Path = field(default_factory=lambda: Path(".testmate/reports"))
    notes_dir: Path = field(default_factory=lambda: Path("notes"))
    last_usage: tuple[str | None, int, int, float] = (None, 0, 0, 0.0)
    written_files: list[str] = field(default_factory=list)
    test_branch: str | None = None
    commit_sha: str | None = None
    report_path: str | None = None
    drilldown_path: str | None = None
    flaky_from_rerun: list[str] = field(default_factory=list)

    def reset_usage(self) -> None:
        self.last_usage = (None, 0, 0, 0.0)

    def get_client(self, tier: ModelTier) -> LLMClient:
        if tier == "strong":
            if self.strong_client is None:
                self.strong_client = create_llm_client(tier="strong")
            return self.strong_client
        if self.cheap_client is None:
            self.cheap_client = create_llm_client(tier="cheap")
        return self.cheap_client


def call_json_agent(
    runtime: AgentRuntime,
    *,
    tier: ModelTier,
    system_prompt: str,
    user_prompt: str,
    output_model: type[BaseModel],
) -> dict[str, Any]:
    """Invoke the configured LLM tier and parse a strict top-level JSON object."""
    runtime.reset_usage()
    client = runtime.get_client(tier)
    response = client.generate(
        LLMRequest(
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            response_schema=output_model.model_json_schema(),
            temperature=0.0,
        )
    )
    runtime.last_usage = (
        response.model_used,
        response.input_tokens,
        response.output_tokens,
        response.token_cost,
    )
    try:
        parsed = json.loads(response.content)
    except json.JSONDecodeError as exc:
        snippet = response.content.strip()[:200]
        raise LLMError(f"Model did not return valid JSON ({exc.msg}): {snippet}") from exc
    if not isinstance(parsed, dict):
        raise LLMError("Model returned valid JSON, but expected a top-level JSON object.")
    return parsed


def live_write_tests(inp: TestWriterAgentInput, runtime: AgentRuntime) -> dict[str, Any]:
    """Run the Test Writer specialist (strong tier) and write safe .py files."""
    if inp.fix_list:
        fix_block = "\n".join(f"- {item}" for item in inp.fix_list)
    else:
        fix_block = "(none — first attempt)"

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
                {"text": "<summary of generated test file(s)>", "source": f"git:{inp.repo_ref}"}
            ],
            "why": [
                {"text": "<why these tests cover the diff>", "source": "notes/test_conventions.md"}
            ],
            "what_is_still_open": [
                {"text": "<missing URL, auth, or selector detail>", "source": "notes/app_layout.md"}
            ],
        },
    }
    user_prompt = WRITER_USER_TEMPLATE.format(
        run_id=inp.run_id,
        repo_ref=inp.repo_ref,
        attempt_number=inp.attempt_number,
        notes_block=_format_notes(inp.notes),
        fix_feedback_block=fix_block,
        diff_text=inp.diff_text,
        output_example_json=json.dumps(output_example, indent=2),
    )
    raw = call_json_agent(
        runtime,
        tier="strong",
        system_prompt=WRITER_SYSTEM_PROMPT,
        user_prompt=user_prompt,
        output_model=TestWriterAgentOutput,
    )
    validated = TestWriterAgentOutput.model_validate(raw)
    _check_stack_policy(validated.generated_files)
    target_dir = runtime.generated_dir or (Path(".testmate/generated") / inp.run_id)
    runtime.written_files = _write_generated_files(validated.generated_files, target_dir)
    return validated.model_dump(mode="json")


def live_review_tests(inp: TestReviewerAgentInput, runtime: AgentRuntime) -> dict[str, Any]:
    """Run deterministic checks + Test Reviewer specialist (strong tier)."""
    files_block = "\n\n".join(
        f"--- {f.path} (target={f.target_type}) ---\n{f.content}" for f in inp.generated_files
    )
    output_example = {
        "approved": False,
        "fix_list": [
            {
                "file_path": inp.generated_files[0].path,
                "severity": "blocker",
                "issue": "<concrete defect found in the generated test>",
                "suggested_fix": "<exact change needed before Jenkins can run it>",
            }
        ],
        "summary": "<one-sentence review verdict>",
        "handoff": {
            "from_step": "review_tests",
            "what_was_done": [
                {"text": "<review summary>", "source": f"review:loop-{inp.loop_number}"}
            ],
            "why": [
                {"text": "<review criteria checked>", "source": "notes/test_conventions.md"}
            ],
            "what_is_still_open": [],
        },
    }
    user_prompt = REVIEWER_USER_TEMPLATE.format(
        run_id=inp.run_id,
        repo_ref=inp.repo_ref,
        loop_number=inp.loop_number,
        notes_block=_format_notes(inp.notes),
        diff_text=inp.diff_text,
        plan_summary=inp.plan_summary,
        files_block=files_block,
        handoff_json=inp.handoff.model_dump_json(indent=2),
        output_example_json=json.dumps(output_example, indent=2),
    )
    raw = call_json_agent(
        runtime,
        tier="strong",
        system_prompt=REVIEWER_SYSTEM_PROMPT,
        user_prompt=user_prompt,
        output_model=TestReviewerAgentOutput,
    )
    validated = TestReviewerAgentOutput.model_validate(raw)
    return _enforce_deterministic_review(inp, validated).model_dump(mode="json")


def live_run_jenkins(inp: JenkinsRunInput, runtime: AgentRuntime) -> dict[str, Any]:
    """Commit approved tests, trigger Jenkins, rerun failures once, and classify results."""
    runtime.reset_usage()
    client = runtime.jenkins_client
    if client is None:
        cfg = get_jenkins_config()
        if cfg is None:
            return placeholder_run_jenkins(inp)
        client = JenkinsClient(cfg)

    branch_name: str | None = None
    commit_sha: str | None = None
    if runtime.commit_repo_dir is not None and runtime.written_files:
        branch_name = f"testmate/{inp.run_id}"
        commit_sha = commit_tests_to_branch(
            repo_dir=runtime.commit_repo_dir,
            branch_name=branch_name,
            test_files=runtime.written_files,
            commit_message=f"Add Testmate approved tests for {inp.run_id}",
            push=runtime.push_branch,
        )
        runtime.test_branch = branch_name
        runtime.commit_sha = commit_sha

    params = {"TEST_BRANCH": branch_name or "main"}
    first = client.run_and_collect(params)

    rerun_build_number: int | None = None
    flaky_from_rerun: list[str] = []
    updated_failures: list[FailureCase] = list(first.failures)

    # Stage 5: rerun failures exactly once to separate flaky tests from deterministic ones.
    if first.environment_ok and first.failures:
        failed_ids = [f.test_id for f in first.failures]
        rerun = client.run_and_collect({**params, "ONLY_TESTS": " ".join(failed_ids)})
        rerun_build_number = rerun.build_number
        still_failing = {f.test_id for f in rerun.failures}
        updated_failures = []
        for item in first.failures:
            if item.test_id in still_failing:
                updated_failures.append(item.model_copy(update={"rerun_status": "failed"}))
            else:
                updated_failures.append(item.model_copy(update={"rerun_status": "passed"}))
                flaky_from_rerun.append(item.test_id)

    runtime.flaky_from_rerun = flaky_from_rerun
    done_text = (
        f"Jenkins build #{first.build_number} env failure ({first.environment_stage})"
        if not first.environment_ok
        else (
            f"Jenkins build #{first.build_number}: {first.failed_tests} failure(s), "
            f"{len(flaky_from_rerun)} flaky on rerun"
        )
    )
    return {
        "build_number": first.build_number,
        "environment_ok": first.environment_ok,
        "environment_stage": first.environment_stage,
        "environment_error": first.environment_error,
        "total_tests": first.total_tests,
        "failed_tests": first.failed_tests,
        "failures": [f.model_dump(mode="json") for f in updated_failures],
        "test_branch": branch_name,
        "commit_sha": commit_sha,
        "rerun_build_number": rerun_build_number,
        "flaky_from_rerun": flaky_from_rerun,
        "log_excerpt": first.log_excerpt,
        "handoff": {
            "from_step": "run_jenkins",
            "what_was_done": [
                {"text": done_text, "source": f"jenkins:#{first.build_number}"}
            ],
            "why": [
                {
                    "text": "Run approved tests on clean Windows agent and rerun failures once",
                    "source": "jenkins/Jenkinsfile",
                }
            ],
            "what_is_still_open": (
                [{"text": "Group root causes in failure analysis", "source": "step:run_jenkins"}]
                if not first.environment_ok or first.failures
                else []
            ),
        },
    }


def live_analyze_failures(inp: FailureAnalystAgentInput, runtime: AgentRuntime) -> dict[str, Any]:
    """Run the Failure Analyst specialist (strong tier)."""
    output_example = {
        "environment_ok": inp.environment_ok,
        "failure_groups": [],
        "flaky_tests": [],
        "summary": "<concise root-cause summary>",
        "handoff": {
            "from_step": "analyze_failures",
            "what_was_done": [
                {
                    "text": f"Analyzed Jenkins build #{inp.build_number}",
                    "source": f"jenkins:#{inp.build_number}",
                }
            ],
            "why": [
                {
                    "text": "Separate environment and product failures",
                    "source": "notes/known_flaky_tests.md",
                }
            ],
            "what_is_still_open": [],
        },
    }
    user_prompt = ANALYST_USER_TEMPLATE.format(
        run_id=inp.run_id,
        build_number=inp.build_number,
        environment_ok=inp.environment_ok,
        environment_error=inp.environment_error or "none",
        notes_block=_format_notes(inp.notes),
        failures_json=json.dumps([f.model_dump(mode="json") for f in inp.failures], indent=2),
        log_excerpt=inp.log_excerpt,
        handoff_json=inp.handoff.model_dump_json(indent=2),
        output_example_json=json.dumps(output_example, indent=2),
    )
    raw = call_json_agent(
        runtime,
        tier="strong",
        system_prompt=ANALYST_SYSTEM_PROMPT,
        user_prompt=user_prompt,
        output_model=FailureAnalystAgentOutput,
    )
    validated = FailureAnalystAgentOutput.model_validate(raw)
    merged_flaky = list(dict.fromkeys([*runtime.flaky_from_rerun, *validated.flaky_tests]))
    for case in inp.failures:
        if case.rerun_status == "passed" and case.test_id not in merged_flaky:
            merged_flaky.append(case.test_id)
    return validated.model_copy(
        update={
            "environment_ok": inp.environment_ok,
            "flaky_tests": merged_flaky,
        }
    ).model_dump(mode="json")


def live_write_report(inp: ReportWriterAgentInput, runtime: AgentRuntime) -> dict[str, Any]:
    """Run the Report Writer specialist (cheap tier) and write HTML + JSON reports."""
    output_example = {
        "html_report": "<html><body><h1>Testmate Report</h1><p>Summary...</p></body></html>",
        "report_summary": "<short QA summary>",
        "drilldown_json": {"run_id": inp.run_id, "build_number": inp.build_number, "groups": []},
        "handoff": {
            "from_step": "write_report",
            "what_was_done": [
                {
                    "text": f"Rendered HTML report for build #{inp.build_number}",
                    "source": f"jenkins:#{inp.build_number}",
                }
            ],
            "why": [
                {"text": "Summarize results for manual QA", "source": "step:analyze_failures"}
            ],
            "what_is_still_open": [],
        },
    }
    user_prompt = REPORT_USER_TEMPLATE.format(
        run_id=inp.run_id,
        repo_ref=inp.repo_ref,
        build_number=inp.build_number,
        environment_ok=inp.environment_ok,
        total_tests=inp.total_tests,
        failed_tests=inp.failed_tests,
        analyst_summary=inp.analyst_summary,
        failure_groups_json=json.dumps(
            [g.model_dump(mode="json") for g in inp.failure_groups], indent=2
        ),
        flaky_tests_json=json.dumps(inp.flaky_tests, indent=2),
        handoff_json=inp.handoff.model_dump_json(indent=2),
        output_example_json=json.dumps(output_example, indent=2),
    )
    raw = call_json_agent(
        runtime,
        tier="cheap",
        system_prompt=REPORT_SYSTEM_PROMPT,
        user_prompt=user_prompt,
        output_model=ReportWriterAgentOutput,
    )
    validated = ReportWriterAgentOutput.model_validate(raw)
    runtime.reports_dir.mkdir(parents=True, exist_ok=True)
    html_file = runtime.reports_dir / f"{inp.run_id}.html"
    json_file = runtime.reports_dir / f"{inp.run_id}.json"
    drilldown = {
        "run_id": inp.run_id,
        "repo_ref": inp.repo_ref,
        "build_number": inp.build_number,
        "environment_ok": inp.environment_ok,
        "total_tests": inp.total_tests,
        "failed_tests": inp.failed_tests,
        "flaky_tests": inp.flaky_tests,
        "analyst_summary": inp.analyst_summary,
        "failure_groups": [g.model_dump(mode="json") for g in inp.failure_groups],
        **validated.drilldown_json,
    }
    html_file.write_text(validated.html_report, encoding="utf-8")
    json_file.write_text(json.dumps(drilldown, indent=2), encoding="utf-8")
    runtime.report_path = str(html_file)
    runtime.drilldown_path = str(json_file)
    return validated.model_copy(update={"drilldown_json": drilldown}).model_dump(mode="json")


def _enforce_deterministic_review(
    inp: TestReviewerAgentInput,
    review: TestReviewerAgentOutput,
) -> TestReviewerAgentOutput:
    """Prevent any LLM from approving tests that fail hard deterministic checks."""
    from agents.test_writer import TestWriterAgentOutput

    writer_snapshot = TestWriterAgentOutput(
        generated_files=inp.generated_files,
        plan_summary=inp.plan_summary,
        handoff=inp.handoff,
    )
    scorecard = evaluate_test_writer_output(writer_snapshot, diff_text=inp.diff_text)
    merged = list(review.fix_list)
    existing_issues = {item.issue.lower() for item in merged}

    deterministic_blockers: list[ReviewIssue] = []
    for check in scorecard.checks:
        if check.name in _HARD_BLOCKER_CHECKS and not check.passed:
            msg = f"[{check.name}] {check.detail}"
            if msg.lower() not in existing_issues:
                deterministic_blockers.append(
                    ReviewIssue(
                        file_path=inp.generated_files[0].path,
                        severity="blocker",
                        issue=msg,
                        suggested_fix=(
                            f"Fix '{check.name}' so the generated pytest code passes validation."
                        ),
                    )
                )

    if not deterministic_blockers:
        has_blocker = any(item.severity == "blocker" for item in merged)
        return review.model_copy(update={"approved": review.approved and not has_blocker})

    merged = deterministic_blockers + merged
    summary = (
        f"Blocked by {len(deterministic_blockers)} deterministic check(s) "
        f"(scorecard {scorecard.passed_count}/{scorecard.total_count})."
    )
    return review.model_copy(update={"approved": False, "fix_list": merged, "summary": summary})


def _format_notes(notes: dict[str, str]) -> str:
    if not notes:
        return "(no notes provided)"
    return "\n\n".join(f"--- {name} ---\n{body.strip()}" for name, body in notes.items())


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
