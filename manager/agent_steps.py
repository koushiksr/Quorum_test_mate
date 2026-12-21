"""Live LangGraph step handlers binding all four specialists via ReAct + external prompts."""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any, Literal

from jinja2 import Environment, FileSystemLoader, select_autoescape
from langchain_core.messages import AIMessage
from langgraph.errors import GraphRecursionError
from langgraph.prebuilt import create_react_agent
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from agents.failure_analyst import (
    FailureAnalystAgentInput,
    FailureAnalystAgentOutput,
    FailureCase,
    FailureGroup,
)
from agents.report_writer import (
    ReportWriterAgentInput,
    ReportWriterAgentOutput,
)
from agents.test_reviewer import (
    ReviewIssue,
    TestReviewerAgentInput,
    TestReviewerAgentOutput,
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
from llm.react_model import LLMClientChatModel
from manager.agent_tools import (
    build_analyst_tools,
    build_reviewer_tools,
    build_writer_tools,
)
from manager.context_retriever import retrieve_context_bundle
from manager.products import ProductProfile
from manager.prompts import load_prompt
from manager.steps import placeholder_run_jenkins
from manager.test_writer_eval import evaluate_test_writer_output
from models.contracts import HandoffNote, JenkinsRunInput
from runlog.store import RunLogStore

AgentStrategy = Literal["auto", "react", "single_shot"]

_PLAYWRIGHT_PATTERN = re.compile(r"\b(import\s+playwright|from\s+playwright)\b", re.IGNORECASE)
_CODE_FENCE_RE = re.compile(r"^```(?:json)?\s*\n?(.*?)\n?```$", re.DOTALL | re.IGNORECASE)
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
        "no_unfilled_placeholders",
        "no_hardcoded_secrets",
    }
)


def _default_strategy() -> AgentStrategy:
    raw = (os.getenv("TESTMATE_AGENT_STRATEGY") or "auto").strip().lower()
    if raw in ("auto", "react", "single_shot"):
        return raw  # type: ignore[return-value]
    return "auto"


def _default_prompt_version() -> str:
    return (os.getenv("TESTMATE_PROMPT_VERSION") or "latest").strip() or "latest"


class _ReportSummaryPayload(BaseModel):
    """Compact LLM output merged into the deterministic Jinja2 QA report template."""

    model_config = ConfigDict(extra="forbid")

    report_summary: str = Field(min_length=1)
    recommended_actions: list[str] = Field(default_factory=list)
    handoff: HandoffNote


@dataclass
class AgentRuntime:
    """Holds injectable LLM clients, product/prompt config, read-only tools context, and usage."""

    strong_client: LLMClient | None = None
    cheap_client: LLMClient | None = None
    jenkins_client: JenkinsClient | None = None
    commit_repo_dir: Path | None = None
    push_branch: bool = False
    generated_dir: Path | None = None
    reports_dir: Path = field(default_factory=lambda: Path(".testmate/reports"))
    traces_dir: Path = field(default_factory=lambda: Path(".testmate/traces"))
    notes_dir: Path = field(default_factory=lambda: Path("notes"))
    prompts_dir: Path = field(default_factory=lambda: Path("prompts"))
    templates_dir: Path = field(default_factory=lambda: Path("templates"))
    product: ProductProfile | None = None
    prompt_version: str = field(default_factory=_default_prompt_version)
    agent_strategy: AgentStrategy = field(default_factory=_default_strategy)
    repo_dir: Path | None = None
    react_max_steps: int = 8
    store: RunLogStore | None = None
    last_usage: tuple[str | None, int, int, float] = (None, 0, 0, 0.0)
    written_files: list[str] = field(default_factory=list)
    test_branch: str | None = None
    commit_sha: str | None = None
    report_path: str | None = None
    drilldown_path: str | None = None
    trace_path: str | None = None
    flaky_from_rerun: list[str] = field(default_factory=list)
    tool_trace: list[dict[str, Any]] = field(default_factory=list)
    active_prompt_version: str = "v1"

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

    def save_tool_trace(self, run_id: str) -> str | None:
        """Persist collected ReAct tool calls and fallback events for UI/timeline inspection."""
        if not self.tool_trace:
            return None
        self.traces_dir.mkdir(parents=True, exist_ok=True)
        dest = self.traces_dir / f"{run_id}.json"
        dest.write_text(json.dumps(self.tool_trace, indent=2), encoding="utf-8")
        self.trace_path = str(dest)
        return self.trace_path


def call_json_agent(
    runtime: AgentRuntime,
    *,
    tier: ModelTier,
    system_prompt: str,
    user_prompt: str,
    output_model: type[BaseModel],
) -> dict[str, Any]:
    """Invoke the configured LLM tier in single-shot JSON schema mode."""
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
    return _parse_json_object(response.content)


def _run_react_or_single_shot(
    runtime: AgentRuntime,
    *,
    tier: ModelTier,
    agent_name: str,
    system_prompt: str,
    user_prompt: str,
    output_model: type[BaseModel],
    tools: list[Any],
) -> dict[str, Any]:
    """Run a bounded read-only create_react_agent loop, with auto fallback if unsupported."""
    if runtime.agent_strategy == "single_shot" or not tools:
        return call_json_agent(
            runtime,
            tier=tier,
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            output_model=output_model,
        )

    runtime.reset_usage()
    client = runtime.get_client(tier)
    chat_model = LLMClientChatModel(client, temperature=0.0)
    react_graph = create_react_agent(chat_model, tools, prompt=system_prompt)
    start_trace_len = len(runtime.tool_trace)

    try:
        result = react_graph.invoke(
            {"messages": [("user", user_prompt)]},
            config={"recursion_limit": max(2, runtime.react_max_steps)},
        )
        runtime.last_usage = chat_model.usage_summary()
        raw_text = _extract_final_ai_text(result.get("messages") or [])
        parsed = _parse_json_object(raw_text)
        output_model.model_validate(parsed)
        return parsed
    except (LLMError, ValidationError, GraphRecursionError, NotImplementedError) as exc:
        react_usage = chat_model.usage_summary()
        runtime.last_usage = react_usage
        if runtime.agent_strategy == "react":
            raise LLMError(f"ReAct agent '{agent_name}' failed: {exc}") from exc

        reason = "tools_unsupported" if _is_tool_unsupported_error(exc) else "schema_refinement"
        runtime.tool_trace.append(
            {
                "agent": agent_name,
                "tool": "system:fallback",
                "input": f"react->single_shot ({reason})",
                "preview": str(exc)[:240],
            }
        )
        gathered = runtime.tool_trace[start_trace_len:]
        findings_block = _format_tool_findings(gathered)
        enriched_prompt = (
            f"{user_prompt}\n\n=== TOOL OBSERVATIONS ===\n{findings_block}"
            if findings_block
            else user_prompt
        )
        parsed = call_json_agent(
            runtime,
            tier=tier,
            system_prompt=system_prompt,
            user_prompt=enriched_prompt,
            output_model=output_model,
        )
        model_used, fb_in, fb_out, fb_cost = runtime.last_usage
        runtime.last_usage = (
            model_used or react_usage[0],
            react_usage[1] + fb_in,
            react_usage[2] + fb_out,
            round(react_usage[3] + fb_cost, 8),
        )
        return parsed


def live_write_tests(inp: TestWriterAgentInput, runtime: AgentRuntime) -> dict[str, Any]:
    """Run the Test Writer specialist (strong tier) using external prompts + read-only tools."""
    prompt = load_prompt(
        "test_writer",
        version=runtime.prompt_version,
        prompts_dir=runtime.prompts_dir,
    )
    runtime.active_prompt_version = prompt.version
    fix_block = (
        "\n".join(f"- {item}" for item in inp.fix_list)
        if inp.fix_list
        else "(none — first attempt)"
    )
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
    notes_bundle = retrieve_context_bundle(
        query=f"{inp.repo_ref}\n{inp.diff_text}",
        notes_map=inp.notes,
        store=runtime.store,
        max_chars=6000,
    )
    user_prompt = prompt.user_template.format(
        run_id=inp.run_id,
        product_summary=_product_summary(runtime),
        repo_ref=inp.repo_ref,
        attempt_number=inp.attempt_number,
        notes_block=notes_bundle.render_notes_block(),
        fix_feedback_block=fix_block,
        diff_text=inp.diff_text,
        output_example_json=json.dumps(output_example, indent=2),
    )
    tools = build_writer_tools(
        repo_dir=runtime.repo_dir,
        notes_map=inp.notes,
        trace_log=runtime.tool_trace,
    )
    raw = _run_react_or_single_shot(
        runtime,
        tier="strong",
        agent_name="write_tests",
        system_prompt=prompt.system_prompt,
        user_prompt=user_prompt,
        output_model=TestWriterAgentOutput,
        tools=tools,
    )
    validated = TestWriterAgentOutput.model_validate(raw)
    _check_stack_policy(validated.generated_files)
    target_dir = runtime.generated_dir or (Path(".testmate/generated") / inp.run_id)
    runtime.written_files = _write_generated_files(validated.generated_files, target_dir)
    return validated.model_dump(mode="json")


def live_review_tests(inp: TestReviewerAgentInput, runtime: AgentRuntime) -> dict[str, Any]:
    """Run Test Reviewer specialist (strong tier) with read-only scorecard + deterministic gate."""
    prompt = load_prompt(
        "test_reviewer",
        version=runtime.prompt_version,
        prompts_dir=runtime.prompts_dir,
    )
    runtime.active_prompt_version = prompt.version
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
    user_prompt = prompt.user_template.format(
        run_id=inp.run_id,
        product_summary=_product_summary(runtime),
        repo_ref=inp.repo_ref,
        loop_number=inp.loop_number,
        notes_block=_format_notes(inp.notes),
        diff_text=inp.diff_text,
        plan_summary=inp.plan_summary,
        files_block=files_block,
        handoff_json=inp.handoff.model_dump_json(indent=2),
        output_example_json=json.dumps(output_example, indent=2),
    )
    tools = build_reviewer_tools(
        repo_dir=runtime.repo_dir,
        notes_map=inp.notes,
        diff_text=inp.diff_text,
        trace_log=runtime.tool_trace,
    )
    raw = _run_react_or_single_shot(
        runtime,
        tier="strong",
        agent_name="review_tests",
        system_prompt=prompt.system_prompt,
        user_prompt=user_prompt,
        output_model=TestReviewerAgentOutput,
        tools=tools,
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
        if runtime.product is not None and runtime.product.jenkins_job:
            cfg = cfg.model_copy(update={"job_name": runtime.product.jenkins_job})
        client = JenkinsClient(cfg)

    branch_name: str | None = None
    commit_sha: str | None = None
    if runtime.commit_repo_dir is not None and runtime.written_files:
        prefix = runtime.product.branch_prefix if runtime.product else "testmate"
        branch_name = f"{prefix.rstrip('/')}/{inp.run_id}"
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
    """Run Failure Analyst (strong tier) with read-only tools and deterministic guardrails."""
    prompt = load_prompt(
        "failure_analyst",
        version=runtime.prompt_version,
        prompts_dir=runtime.prompts_dir,
    )
    runtime.active_prompt_version = prompt.version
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
    notes_bundle = retrieve_context_bundle(
        query=f"{inp.environment_error or ''}\n{inp.log_excerpt}\n"
        + " ".join(f.test_id for f in inp.failures),
        notes_map=inp.notes,
        store=runtime.store,
        max_chars=6000,
    )
    user_prompt = prompt.user_template.format(
        run_id=inp.run_id,
        product_summary=_product_summary(runtime),
        build_number=inp.build_number,
        environment_ok=inp.environment_ok,
        environment_error=inp.environment_error or "none",
        notes_block=notes_bundle.render_notes_block(),
        failures_json=json.dumps([f.model_dump(mode="json") for f in inp.failures], indent=2),
        log_excerpt=inp.log_excerpt,
        handoff_json=inp.handoff.model_dump_json(indent=2),
        output_example_json=json.dumps(output_example, indent=2),
    )
    tools = build_analyst_tools(
        notes_map=inp.notes,
        log_excerpt=inp.log_excerpt,
        store=runtime.store,
        trace_log=runtime.tool_trace,
    )
    raw = _run_react_or_single_shot(
        runtime,
        tier="strong",
        agent_name="analyze_failures",
        system_prompt=prompt.system_prompt,
        user_prompt=user_prompt,
        output_model=FailureAnalystAgentOutput,
        tools=tools,
    )
    validated = FailureAnalystAgentOutput.model_validate(raw)
    return _enforce_deterministic_analysis(inp, validated, runtime).model_dump(mode="json")


def live_write_report(inp: ReportWriterAgentInput, runtime: AgentRuntime) -> dict[str, Any]:
    """Summarize findings with cheap tier and render deterministic Jinja2 HTML + JSON reports."""
    prompt = load_prompt(
        "report_writer",
        version=runtime.prompt_version,
        prompts_dir=runtime.prompts_dir,
    )
    runtime.active_prompt_version = prompt.version
    output_example = {
        "report_summary": "<concise executive summary under 3 sentences for manual QA>",
        "recommended_actions": ["<next concrete action for QA or engineering>"],
        "handoff": {
            "from_step": "write_report",
            "what_was_done": [
                {
                    "text": f"Summarized QA report for build #{inp.build_number}",
                    "source": f"jenkins:#{inp.build_number}",
                }
            ],
            "why": [
                {"text": "Summarize results for manual QA", "source": "step:analyze_failures"}
            ],
            "what_is_still_open": [],
        },
    }
    user_prompt = prompt.user_template.format(
        run_id=inp.run_id,
        product_summary=_product_summary(runtime),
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
        system_prompt=prompt.system_prompt,
        user_prompt=user_prompt,
        output_model=_ReportSummaryPayload,
    )
    summary_payload = _ReportSummaryPayload.model_validate(raw)

    product_name = runtime.product.display_name if runtime.product else "Generic Enterprise Product"
    html_report = _render_qa_report_html(
        templates_dir=runtime.templates_dir,
        run_id=inp.run_id,
        product_name=product_name,
        repo_ref=inp.repo_ref,
        build_number=inp.build_number,
        environment_ok=inp.environment_ok,
        total_tests=inp.total_tests,
        failed_tests=inp.failed_tests,
        failure_groups=inp.failure_groups,
        flaky_tests=inp.flaky_tests,
        report_summary=summary_payload.report_summary,
        recommended_actions=summary_payload.recommended_actions,
        prompt_version=prompt.version,
    )

    drilldown: dict[str, Any] = {
        "run_id": inp.run_id,
        "product_id": runtime.product.product_id if runtime.product else "generic_enterprise",
        "product_name": product_name,
        "prompt_version": prompt.version,
        "agent_strategy": runtime.agent_strategy,
        "repo_ref": inp.repo_ref,
        "build_number": inp.build_number,
        "environment_ok": inp.environment_ok,
        "total_tests": inp.total_tests,
        "failed_tests": inp.failed_tests,
        "flaky_tests": inp.flaky_tests,
        "analyst_summary": inp.analyst_summary,
        "report_summary": summary_payload.report_summary,
        "recommended_actions": summary_payload.recommended_actions,
        "failure_groups": [g.model_dump(mode="json") for g in inp.failure_groups],
        "tool_trace_count": len(runtime.tool_trace),
    }

    runtime.reports_dir.mkdir(parents=True, exist_ok=True)
    html_file = runtime.reports_dir / f"{inp.run_id}.html"
    json_file = runtime.reports_dir / f"{inp.run_id}.json"
    html_file.write_text(html_report, encoding="utf-8")
    json_file.write_text(json.dumps(drilldown, indent=2), encoding="utf-8")
    runtime.report_path = str(html_file)
    runtime.drilldown_path = str(json_file)

    output = ReportWriterAgentOutput(
        html_report=html_report,
        report_summary=summary_payload.report_summary,
        drilldown_json=drilldown,
        handoff=summary_payload.handoff,
    )
    return output.model_dump(mode="json")


def _enforce_deterministic_review(
    inp: TestReviewerAgentInput,
    review: TestReviewerAgentOutput,
) -> TestReviewerAgentOutput:
    """Prevent any LLM from approving tests that fail hard deterministic checks."""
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


def _enforce_deterministic_analysis(
    inp: FailureAnalystAgentInput,
    validated: FailureAnalystAgentOutput,
    runtime: AgentRuntime,
) -> FailureAnalystAgentOutput:
    """Guarantee environment and rerun-verified flaky groups are never dropped by an LLM."""
    merged_flaky = list(dict.fromkeys([*runtime.flaky_from_rerun, *validated.flaky_tests]))
    for case in inp.failures:
        if case.rerun_status == "passed" and case.test_id not in merged_flaky:
            merged_flaky.append(case.test_id)

    groups = list(validated.failure_groups)
    if not inp.environment_ok and not any(g.category == "environment" for g in groups):
        groups.append(
            FailureGroup(
                group_id="env-auto-1",
                root_cause=inp.environment_error or "Environment failure (install/launch/agent).",
                category="environment",
                confidence="high",
                test_ids=["environment::setup"],
                evidence=f"jenkins:#{inp.build_number}",
                suggested_owner="devops-release",
            )
        )

    if merged_flaky and not any(g.category == "flaky" for g in groups):
        groups.append(
            FailureGroup(
                group_id="flaky-auto-1",
                root_cause="Test(s) failed initially and passed on rerun or matched flaky notes.",
                category="flaky",
                confidence="high",
                test_ids=list(merged_flaky),
                evidence=f"jenkins:#{inp.build_number} (rerun passed)",
                suggested_owner="qa-automation",
            )
        )

    return validated.model_copy(
        update={
            "environment_ok": inp.environment_ok,
            "failure_groups": groups,
            "flaky_tests": merged_flaky,
        }
    )


def _render_qa_report_html(
    *,
    templates_dir: Path,
    run_id: str,
    product_name: str,
    repo_ref: str,
    build_number: int,
    environment_ok: bool,
    total_tests: int,
    failed_tests: int,
    failure_groups: list[FailureGroup],
    flaky_tests: list[str],
    report_summary: str,
    recommended_actions: list[str],
    prompt_version: str,
) -> str:
    env = Environment(
        loader=FileSystemLoader(str(templates_dir)),
        autoescape=select_autoescape(["html", "j2", "xml"]),
    )
    template = env.get_template("qa_report.html.j2")
    return template.render(
        run_id=run_id,
        product_name=product_name,
        repo_ref=repo_ref,
        build_number=build_number,
        environment_ok=environment_ok,
        total_tests=total_tests,
        failed_tests=failed_tests,
        failure_groups=[g.model_dump(mode="json") for g in failure_groups],
        flaky_tests=flaky_tests,
        report_summary=report_summary,
        recommended_actions=recommended_actions,
        prompt_version=prompt_version,
    )


def _parse_json_object(raw_text: str) -> dict[str, Any]:
    cleaned = raw_text.strip()
    fence_match = _CODE_FENCE_RE.match(cleaned)
    if fence_match:
        cleaned = fence_match.group(1).strip()

    try:
        parsed = json.loads(cleaned)
    except json.JSONDecodeError as first_exc:
        start = cleaned.find("{")
        end = cleaned.rfind("}")
        if start != -1 and end > start:
            try:
                parsed = json.loads(cleaned[start : end + 1])
            except json.JSONDecodeError:
                snippet = raw_text.strip()[:200]
                raise LLMError(
                    f"Model did not return valid JSON ({first_exc.msg}): {snippet}"
                ) from first_exc
        else:
            snippet = raw_text.strip()[:200]
            raise LLMError(
                f"Model did not return valid JSON ({first_exc.msg}): {snippet}"
            ) from first_exc

    if not isinstance(parsed, dict):
        raise LLMError("Model returned valid JSON, but expected a top-level JSON object.")
    return parsed


def _extract_final_ai_text(messages: list[Any]) -> str:
    for msg in reversed(messages):
        if isinstance(msg, AIMessage) and msg.content:
            return str(msg.content)
    return ""


def _is_tool_unsupported_error(exc: Exception) -> bool:
    if isinstance(exc, NotImplementedError):
        return True
    text = str(exc).lower()
    markers = (
        "does not support tools",
        "tools are not supported",
        "tool calling",
        "unsupported parameter: 'tools'",
        'unknown field "tools"',
        "unrecognized request argument",
        "not support tool",
    )
    return any(m in text for m in markers) or ("400" in text and "tool" in text)


def _format_tool_findings(entries: list[dict[str, Any]]) -> str:
    lines = []
    for entry in entries:
        if entry.get("tool") == "system:fallback":
            continue
        lines.append(
            f"- {entry.get('tool')}({entry.get('input', '')}) -> {entry.get('preview', '')}"
        )
    return "\n".join(lines[:10])


def _product_summary(runtime: AgentRuntime) -> str:
    if runtime.product is not None:
        return runtime.product.summary()
    return "Generic Enterprise Product (id=generic_enterprise, type=hybrid)"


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
