"""Tests for Enterprise v2: external prompts, multi-product profiles, ReAct, Jinja2, and UI."""

from __future__ import annotations

import hashlib
import hmac
import json
import time
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from agents.failure_analyst import (
    FailureAnalystAgentInput,
    FailureAnalystAgentOutput,
    FailureCase,
)
from agents.report_writer import ReportWriterAgentInput
from llm.anthropic_adapter import AnthropicAdapter
from llm.base import LLMError, LLMRequest, LLMResponse, LLMToolTurn, ToolCallRequest
from llm.gemini_adapter import GeminiAdapter
from llm.openai_adapter import OpenAIAdapter
from manager.agent_steps import (
    AgentRuntime,
    _enforce_deterministic_analysis,
    live_write_report,
    live_write_tests,
)
from manager.agent_tools import build_analyst_tools, build_writer_tools
from manager.products import (
    build_custom_product,
    list_products,
    load_product,
    merge_product_notes,
)
from manager.prompts import list_all_prompts, list_prompt_versions, load_prompt
from models.contracts import HandoffNote, SourcedItem
from runlog.store import SqliteRunLogStore
from ui.app import create_app


def _handoff(step: str) -> HandoffNote:
    return HandoffNote(
        from_step=step,
        what_was_done=[SourcedItem(text="did work", source=f"step:{step}")],
        why=[SourcedItem(text="policy", source="notes/test_conventions.md")],
        what_is_still_open=[],
    )


def _valid_writer_payload() -> dict[str, Any]:
    return {
        "generated_files": [
            {
                "path": "tests/test_dispatch.py",
                "content": (
                    "import requests\n\n"
                    "def test_dispatch_status() -> None:\n"
                    "    resp = requests.post('http://localhost:3000/api/admin/send-dispatch-report')\n"
                    "    assert resp.status_code == 200\n"
                ),
                "target_type": "api",
                "rationale": "Verify send-dispatch-report endpoint.",
            }
        ],
        "plan_summary": "Verify send-dispatch-report returns 200.",
        "handoff": _handoff("write_tests").model_dump(mode="json"),
    }


def test_prompts_loader_reads_and_sorts_versions(tmp_path: Path) -> None:
    all_prompts = list_all_prompts("prompts")
    assert set(all_prompts) >= {
        "test_writer",
        "test_reviewer",
        "failure_analyst",
        "report_writer",
    }
    v1 = load_prompt("test_writer", version="v1", prompts_dir="prompts")
    assert v1.version == "v1"
    assert "{product_summary}" in v1.user_template

    agent_dir = tmp_path / "test_writer"
    agent_dir.mkdir(parents=True)
    for ver in ("v2", "v10"):
        (agent_dir / f"{ver}.md").write_text(
            f"---\nagent: test_writer\nversion: {ver}\ntier: strong\n---\n"
            f"## SYSTEM\nSys {ver}\n## USER\nUser {ver}\n",
            encoding="utf-8",
        )
    assert list_prompt_versions("test_writer", prompts_dir=tmp_path) == ["v2", "v10"]
    assert load_prompt("test_writer", version="latest", prompts_dir=tmp_path).version == "v10"


def test_products_loader_and_notes_merge() -> None:
    products = list_products("products")
    ids = {p.product_id for p in products}
    assert {"ai_job_bot", "windows_desktop_sample", "generic_enterprise"}.issubset(ids)

    job_bot = load_product("ai_job_bot", products_dir="products")
    assert "selenium" in job_bot.test_stack
    merged = merge_product_notes(job_bot, shared_notes_dir="notes")
    assert any(k.startswith("notes/") for k in merged)
    assert any("ai_job_bot/notes/" in k for k in merged)

    custom = build_custom_product(display_name="SupportAssist Desktop", product_type="desktop")
    assert custom.product_id == "supportassist_desktop"
    assert "pywinauto" in custom.test_stack


def test_adapters_generate_with_tools_via_mock_transport() -> None:
    sample_tools = [
        {
            "type": "function",
            "function": {
                "name": "ping",
                "description": "Ping service",
                "parameters": {"type": "object", "properties": {"target": {"type": "string"}}},
            },
        }
    ]

    def openai_handler(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "model": "qwen2.5:3b",
                "choices": [
                    {
                        "message": {
                            "content": "",
                            "tool_calls": [
                                {
                                    "id": "call_1",
                                    "type": "function",
                                    "function": {
                                        "name": "ping",
                                        "arguments": json.dumps({"target": "ok"}),
                                    },
                                }
                            ],
                        }
                    }
                ],
                "usage": {"prompt_tokens": 12, "completion_tokens": 5},
            },
        )

    oa = OpenAIAdapter(
        model="qwen2.5:3b",
        api_key="test",
        http_client=httpx.Client(transport=httpx.MockTransport(openai_handler)),
    )
    turn = oa.generate_with_tools(messages=[{"role": "user", "content": "hi"}], tools=sample_tools)
    assert turn.tool_calls[0].name == "ping"
    assert turn.tool_calls[0].args == {"target": "ok"}
    assert turn.input_tokens == 12

    def anthropic_handler(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "model": "claude-test",
                "content": [
                    {"type": "tool_use", "id": "tu_1", "name": "ping", "input": {"target": "a"}}
                ],
                "usage": {"input_tokens": 20, "output_tokens": 7},
            },
        )

    ant = AnthropicAdapter(
        model="claude-test",
        api_key="test",
        http_client=httpx.Client(transport=httpx.MockTransport(anthropic_handler)),
    )
    aturn = ant.generate_with_tools(
        messages=[
            {"role": "system", "content": "sys"},
            {"role": "user", "content": "hi"},
        ],
        tools=sample_tools,
    )
    assert aturn.tool_calls[0].id == "tu_1"
    assert aturn.tool_calls[0].args == {"target": "a"}

    def gemini_handler(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "candidates": [
                    {
                        "content": {
                            "parts": [{"functionCall": {"name": "ping", "args": {"target": "g"}}}]
                        }
                    }
                ],
                "usageMetadata": {"promptTokenCount": 9, "candidatesTokenCount": 4},
            },
        )

    gem = GeminiAdapter(
        model="gemini-test",
        api_key="test",
        http_client=httpx.Client(transport=httpx.MockTransport(gemini_handler)),
    )
    gturn = gem.generate_with_tools(
        messages=[{"role": "user", "content": "hi"}],
        tools=sample_tools,
    )
    assert gturn.tool_calls[0].name == "ping"
    assert gturn.tool_calls[0].args == {"target": "g"}


def test_agent_tools_are_read_only_and_block_traversal(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "app.py").write_text("def hello():\n    return 'world'\n", encoding="utf-8")
    outside = tmp_path / "secret.txt"
    outside.write_text("DO_NOT_READ", encoding="utf-8")

    trace: list[dict[str, Any]] = []
    tools = {
        t.name: t
        for t in build_writer_tools(
            repo_dir=repo,
            notes_map={"notes/conventions.md": "Use Selenium."},
            trace_log=trace,
        )
    }
    assert "Denied" in tools["read_repo_file"].invoke({"relative_path": "../secret.txt"})
    assert "world" in tools["search_repo"].invoke({"query": "world"})
    assert "OK:" in tools["validate_pytest_syntax"].invoke(
        {"code": "def test_ok():\n    assert 1 == 1\n"}
    )
    assert "SYNTAX ERROR" in tools["validate_pytest_syntax"].invoke({"code": "def test_bad(:\n"})

    store = SqliteRunLogStore(":memory:")
    analyst_tools = {
        t.name: t
        for t in build_analyst_tools(
            notes_map={"notes/flaky.md": "test_x"},
            log_excerpt="line 1\nERROR: boom\nline 3",
            store=store,
            trace_log=trace,
        )
    }
    assert "L2: ERROR: boom" in analyst_tools["search_jenkins_log"].invoke({"keyword": "error"})
    assert analyst_tools["query_past_runs"].invoke({"limit": 3}) == "[]"
    assert len(trace) >= 5


def test_react_agent_calls_tool_and_accumulates_usage(tmp_path: Path) -> None:
    class _ToolLLM:
        def __init__(self) -> None:
            self.turns = 0

        def generate(self, _req: LLMRequest) -> LLMResponse:
            raise AssertionError("Should not fall back when tool loop succeeds.")

        def generate_with_tools(
            self,
            *,
            messages: list[dict[str, Any]],
            tools: list[dict[str, Any]],
            temperature: float = 0.0,
        ) -> LLMToolTurn:
            del temperature
            self.turns += 1
            assert any(t["function"]["name"] == "validate_pytest_syntax" for t in tools)
            if self.turns == 1:
                return LLMToolTurn(
                    content="",
                    tool_calls=[
                        ToolCallRequest(
                            id="c1",
                            name="validate_pytest_syntax",
                            args={"code": "def test_dispatch():\n    assert 200 == 200\n"},
                        )
                    ],
                    model_used="react-model",
                    input_tokens=100,
                    output_tokens=20,
                    token_cost=0.01,
                )
            assert any(m.get("role") == "tool" and "OK:" in m.get("content", "") for m in messages)
            return LLMToolTurn(
                content=f"```json\n{json.dumps(_valid_writer_payload())}\n```",
                tool_calls=[],
                model_used="react-model",
                input_tokens=120,
                output_tokens=80,
                token_cost=0.02,
            )

    from agents.test_writer import TestWriterAgentInput

    runtime = AgentRuntime(
        strong_client=_ToolLLM(),
        generated_dir=tmp_path / "gen",
        traces_dir=tmp_path / "traces",
        agent_strategy="react",
        product=load_product("ai_job_bot"),
    )
    inp = TestWriterAgentInput(
        run_id="react-run-1",
        repo_ref="koushiksr/ai_job_bot@17ce97b",
        diff_text="+ send-dispatch-report endpoint updated",
        notes={"notes/test_conventions.md": "Use requests."},
    )
    out = live_write_tests(inp, runtime)
    assert out["generated_files"][0]["path"] == "tests/test_dispatch.py"
    assert runtime.last_usage == ("react-model", 220, 100, 0.03)
    assert any(t["tool"] == "validate_pytest_syntax" for t in runtime.tool_trace)


def test_auto_fallback_vs_strict_react_when_tools_unsupported(tmp_path: Path) -> None:
    class _NoToolLLM:
        def generate(self, _req: LLMRequest) -> LLMResponse:
            return LLMResponse(
                content=json.dumps(_valid_writer_payload()),
                model_used="fallback-model",
                input_tokens=50,
                output_tokens=40,
                token_cost=0.005,
            )

        def generate_with_tools(
            self,
            *,
            messages: list[dict[str, Any]],
            tools: list[dict[str, Any]],
            temperature: float = 0.0,
        ) -> LLMToolTurn:
            del messages, tools, temperature
            raise LLMError("ollama HTTP 400: tinyllama does not support tools")

    from agents.test_writer import TestWriterAgentInput

    inp = TestWriterAgentInput(
        run_id="fb-1",
        repo_ref="main",
        diff_text="+ send-dispatch-report",
        notes={},
    )
    auto_rt = AgentRuntime(
        strong_client=_NoToolLLM(),
        generated_dir=tmp_path / "auto",
        agent_strategy="auto",
    )
    out = live_write_tests(inp, auto_rt)
    assert out["generated_files"][0]["path"] == "tests/test_dispatch.py"
    assert any(t["tool"] == "system:fallback" for t in auto_rt.tool_trace)

    strict_rt = AgentRuntime(
        strong_client=_NoToolLLM(),
        generated_dir=tmp_path / "strict",
        agent_strategy="react",
    )
    with pytest.raises(LLMError, match="does not support tools"):
        live_write_tests(inp, strict_rt)


def test_deterministic_analysis_guardrails_and_jinja_xss_escaping(tmp_path: Path) -> None:
    inp = FailureAnalystAgentInput(
        run_id="an-1",
        build_number=77,
        environment_ok=False,
        environment_error="msiexec exited 1603",
        failures=[
            FailureCase(
                test_id="tests/test_web.py::test_login",
                error_message="TimeoutException",
                rerun_status="passed",
            )
        ],
        handoff=_handoff("run_jenkins"),
    )
    empty_llm_out = FailureAnalystAgentOutput(
        environment_ok=True,
        failure_groups=[],
        flaky_tests=[],
        summary="no issues",
        handoff=_handoff("analyze_failures"),
    )
    enforced = _enforce_deterministic_analysis(inp, empty_llm_out, AgentRuntime())
    assert enforced.environment_ok is False
    cats = {g.category for g in enforced.failure_groups}
    assert {"environment", "flaky"}.issubset(cats)
    assert "tests/test_web.py::test_login" in enforced.flaky_tests

    class _CheapLLM:
        def generate(self, _req: LLMRequest) -> LLMResponse:
            return LLMResponse(
                content=json.dumps(
                    {
                        "report_summary": "<script>alert(1)</script> Env failed.",
                        "recommended_actions": ["Check <b>installer</b>"],
                        "handoff": _handoff("write_report").model_dump(mode="json"),
                    }
                ),
                model_used="cheap-j2",
                input_tokens=30,
                output_tokens=20,
                token_cost=0.0,
            )

        def generate_with_tools(
            self,
            *,
            messages: list[dict[str, Any]],
            tools: list[dict[str, Any]],
            temperature: float = 0.0,
        ) -> LLMToolTurn:
            del messages, tools, temperature
            raise NotImplementedError

    rep_rt = AgentRuntime(
        cheap_client=_CheapLLM(),
        reports_dir=tmp_path / "reports",
        product=load_product("windows_desktop_sample"),
    )
    rep_in = ReportWriterAgentInput(
        run_id="rep-xss-1",
        repo_ref="main",
        build_number=77,
        environment_ok=False,
        total_tests=5,
        failed_tests=1,
        failure_groups=enforced.failure_groups,
        flaky_tests=enforced.flaky_tests,
        analyst_summary="Env install failed.",
        handoff=enforced.handoff,
    )
    rep_out = live_write_report(rep_in, rep_rt)
    html = rep_out["html_report"]
    assert "<script>alert(1)</script>" not in html
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html
    assert "Windows Desktop App (Sample)" in html
    assert Path(rep_rt.report_path or "").is_file()
    assert Path(rep_rt.drilldown_path or "").is_file()


def test_fastapi_ui_endpoints_approval_gate_feedback_and_webhook(tmp_path: Path) -> None:
    app = create_app(
        db_path=tmp_path / "ui.db",
        reports_dir=tmp_path / "reports",
        traces_dir=tmp_path / "traces",
        webhook_secret="topsecret",
    )
    client = TestClient(app)

    assert client.get("/").status_code == 200
    assert client.get("/api/health").json()["status"] == "ok"
    assert len(client.get("/api/products").json()) >= 3
    assert "test_writer" in client.get("/api/prompts").json()
    assert client.post("/api/evals/mock").json()["passed_cases"] == 3

    # Start a placeholder run that pauses at human approval.
    started = client.post(
        "/api/runs",
        json={
            "product_id": "windows_desktop_sample",
            "mode": "placeholder",
            "require_approval": True,
        },
    )
    assert started.status_code == 202
    run_id = started.json()["run_id"]

    # Wait briefly until the workflow pauses for approval.
    awaiting = False
    for _ in range(40):
        detail = client.get(f"/api/runs/{run_id}").json()
        if detail.get("awaiting_approval"):
            awaiting = True
            break
        time.sleep(0.05)
    assert awaiting is True

    assert client.post(f"/api/runs/{run_id}/approve", json={"approved": True}).status_code == 200

    final_status = None
    for _ in range(40):
        detail = client.get(f"/api/runs/{run_id}").json()
        run_obj = detail.get("run") or {}
        if run_obj.get("status") in ("passed", "failed"):
            final_status = run_obj["status"]
            break
        time.sleep(0.05)
    assert final_status == "passed"

    fb = client.post(
        f"/api/runs/{run_id}/feedback",
        json={"test_id": "tests/t.py::test_a", "verdict": "flaky", "recorded_by": "qa"},
    )
    assert fb.status_code == 201
    assert client.get(f"/api/runs/{run_id}").json()["feedback"][0]["verdict"] == "flaky"

    # Path traversal rejected on report endpoints.
    assert client.get("/api/runs/..%2Fsecret/report.html").status_code in (400, 404)

    # Webhook HMAC verification.
    body = json.dumps({"repository": {"full_name": "org/app"}, "after": "abcdef123456"}).encode()
    assert client.post("/webhook/git", content=body).status_code == 401
    sig = "sha256=" + hmac.new(b"topsecret", body, hashlib.sha256).hexdigest()
    ok = client.post(
        "/webhook/git",
        content=body,
        headers={"X-Hub-Signature-256": sig, "Content-Type": "application/json"},
    )
    assert ok.status_code == 202
    assert ok.json()["status"] == "accepted"
