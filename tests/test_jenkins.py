"""Tests for Stage 4 Jenkins client, branch commit, and Stage 5 flaky rerun detection."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import httpx
import pytest

from jenkins.client import JenkinsClient, JenkinsConfig, classify_jenkins_result
from jenkins.git_commit import commit_tests_to_branch
from llm.base import LLMRequest, LLMResponse, LLMToolTurn
from manager.agent_steps import AgentRuntime
from manager.workflow import run_workflow
from models.contracts import RunRequest
from models.runlog import RunStatus
from runlog.store import SqliteRunLogStore


def test_classify_jenkins_result_separates_env_and_test_failures() -> None:
    env_res = classify_jenkins_result(
        build_number=55,
        build_json={"result": "FAILURE", "url": "https://ci/55"},
        test_report=None,
        console_log="msiexec /i app.msi exited 1603\nTESTMATE_ENV_FAILURE: install\n",
    )
    assert env_res.environment_ok is False
    assert env_res.environment_stage == "install"
    assert env_res.failed_tests == 0

    launch_res = classify_jenkins_result(
        build_number=56,
        build_json={"result": "FAILURE"},
        test_report=None,
        console_log="Product build failed to launch within timeout",
    )
    assert launch_res.environment_ok is False
    assert launch_res.environment_stage == "launch"

    test_res = classify_jenkins_result(
        build_number=57,
        build_json={"result": "UNSTABLE"},
        test_report={
            "passCount": 3,
            "failCount": 1,
            "skipCount": 0,
            "suites": [
                {
                    "cases": [
                        {
                            "className": "tests.test_app",
                            "name": "test_login",
                            "status": "FAILED",
                            "errorDetails": "AssertionError: bad status",
                            "errorStackTrace": "trace...",
                        }
                    ]
                }
            ],
        },
        console_log="pytest finished",
    )
    assert test_res.environment_ok is True
    assert test_res.total_tests == 4
    assert test_res.failed_tests == 1
    assert test_res.failures[0].test_id == "tests.test_app::test_login"


def test_jenkins_client_triggers_polls_and_collects_with_rerun() -> None:
    call_count = 0
    seen_params: list[dict[str, str]] = []

    def handler(req: httpx.Request) -> httpx.Response:
        nonlocal call_count
        url = str(req.url)
        if "/buildWithParameters" in url:
            call_count += 1
            seen_params.append(dict(req.url.params))
            return httpx.Response(
                201, headers={"Location": f"https://ci.local/queue/item/{call_count}/"}
            )
        if "/queue/item/1/" in url:
            return httpx.Response(200, json={"executable": {"number": 10}})
        if "/queue/item/2/" in url:
            return httpx.Response(200, json={"executable": {"number": 11}})
        if url.endswith("/10/api/json"):
            return httpx.Response(200, json={"building": False, "result": "UNSTABLE"})
        if url.endswith("/11/api/json"):
            return httpx.Response(200, json={"building": False, "result": "UNSTABLE"})
        if url.endswith("/10/consoleText") or url.endswith("/11/consoleText"):
            return httpx.Response(200, text="pytest run finished")
        if url.endswith("/10/testReport/api/json"):
            return httpx.Response(
                200,
                json={
                    "passCount": 1,
                    "failCount": 2,
                    "skipCount": 0,
                    "suites": [
                        {
                            "cases": [
                                {
                                    "className": "tests.t",
                                    "name": "test_flaky",
                                    "status": "FAILED",
                                    "errorDetails": "Timeout",
                                },
                                {
                                    "className": "tests.t",
                                    "name": "test_real_bug",
                                    "status": "FAILED",
                                    "errorDetails": "500 Internal Server Error",
                                },
                            ]
                        }
                    ],
                },
            )
        if url.endswith("/11/testReport/api/json"):
            return httpx.Response(
                200,
                json={
                    "passCount": 1,
                    "failCount": 1,
                    "skipCount": 0,
                    "suites": [
                        {
                            "cases": [
                                {
                                    "className": "tests.t",
                                    "name": "test_real_bug",
                                    "status": "FAILED",
                                    "errorDetails": "500 Internal Server Error",
                                },
                            ]
                        }
                    ],
                },
            )
        return httpx.Response(404)

    cfg = JenkinsConfig(
        base_url="https://ci.local",
        job_name="testmate",
        username="bot",
        has_api_token=True,
        poll_interval_seconds=0.0,
        timeout_seconds=10.0,
    )
    jenkins = JenkinsClient(
        cfg,
        api_token="tok",
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
    )

    class _FakeLLM:
        def __init__(self, payloads: list[str], model: str) -> None:
            self.payloads = list(payloads)
            self.model = model

        def generate(self, _req: LLMRequest) -> LLMResponse:
            return LLMResponse(
                content=self.payloads.pop(0),
                model_used=self.model,
                input_tokens=100,
                output_tokens=50,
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
            raise NotImplementedError("Single-shot fake LLM does not support tools.")

    handoff = {
        "from_step": "write_tests",
        "what_was_done": [{"text": "done", "source": "git:main"}],
        "why": [{"text": "why", "source": "notes/test_conventions.md"}],
        "what_is_still_open": [],
    }
    writer_out = json.dumps(
        {
            "generated_files": [
                {
                    "path": "tests/test_dispatch.py",
                    "content": (
                        "import requests\n"
                        "def test_dispatch_status() -> None:\n"
                        "    assert requests.get('http://localhost').status_code == 200\n"
                    ),
                    "target_type": "api",
                    "rationale": "Check dispatch endpoint.",
                }
            ],
            "plan_summary": "Check dispatch endpoint.",
            "handoff": handoff,
        }
    )
    reviewer_out = json.dumps(
        {
            "approved": True,
            "fix_list": [],
            "summary": "Approved.",
            "handoff": {**handoff, "from_step": "review_tests"},
        }
    )
    analyst_out = json.dumps(
        {
            "environment_ok": True,
            "failure_groups": [
                {
                    "group_id": "g1",
                    "root_cause": "Server 500 error",
                    "category": "product_bug",
                    "confidence": "high",
                    "test_ids": ["tests.t::test_real_bug"],
                    "evidence": "jenkins:#10",
                    "suggested_owner": "backend",
                }
            ],
            "flaky_tests": [],
            "summary": "1 real bug found.",
            "handoff": {**handoff, "from_step": "analyze_failures"},
        }
    )
    report_out = json.dumps(
        {
            "report_summary": "1 bug, 1 flaky.",
            "recommended_actions": ["Triage server 500 error."],
            "handoff": {**handoff, "from_step": "write_report"},
        }
    )

    store = SqliteRunLogStore(":memory:")
    runtime = AgentRuntime(
        strong_client=_FakeLLM([writer_out, reviewer_out, analyst_out], "strong"),
        cheap_client=_FakeLLM([report_out], "cheap"),
        jenkins_client=jenkins,
        generated_dir=Path(".testmate/tmp_unused_not_created"),
        agent_strategy="single_shot",
    )
    # Use a clean temp dir for generated/reports via pytest? Override after construction:
    import tempfile

    with tempfile.TemporaryDirectory() as td:
        runtime.generated_dir = Path(td) / "gen"
        runtime.reports_dir = Path(td) / "reports"
        result = run_workflow(
            RunRequest(repo_ref="main", diff_text="diff --git a/dispatch.py b/dispatch.py\n+x=1"),
            mode="live",
            store=store,
            runtime=runtime,
        )
        assert result.status == RunStatus.PASSED
        assert len(seen_params) == 2
        assert "ONLY_TESTS" in seen_params[1]
        assert "tests.t::test_flaky" in seen_params[1]["ONLY_TESTS"]
        assert runtime.flaky_from_rerun == ["tests.t::test_flaky"]
        assert runtime.drilldown_path is not None
        drilldown = json.loads(Path(runtime.drilldown_path).read_text(encoding="utf-8"))
        assert drilldown["flaky_tests"] == ["tests.t::test_flaky"]


def test_commit_tests_to_branch_commits_on_new_branch_and_blocks_main(tmp_path: Path) -> None:
    repo = tmp_path / "product"
    repo.mkdir()
    subprocess.run(["git", "init", "-b", "main"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.email", "t@example.com"], cwd=repo, check=True)
    (repo / "README.md").write_text("hi\n", encoding="utf-8")
    subprocess.run(["git", "add", "README.md"], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=repo, check=True, capture_output=True)

    test_file = tmp_path / "test_smoke.py"
    test_file.write_text("def test_ok() -> None:\n    assert 1 == 1\n", encoding="utf-8")

    with pytest.raises(ValueError, match="main/master"):
        commit_tests_to_branch(
            repo_dir=repo,
            branch_name="main",
            test_files=[str(test_file)],
            commit_message="should fail",
        )

    sha = commit_tests_to_branch(
        repo_dir=repo,
        branch_name="testmate/run-42",
        test_files=[str(test_file)],
        commit_message="Add approved tests",
    )
    assert len(sha) == 40
    branch = subprocess.run(
        ["git", "rev-parse", "--abbrev-ref", "HEAD"],
        cwd=repo,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    assert branch == "testmate/run-42"
    assert (repo / "tests" / "generated" / "test_smoke.py").exists()
