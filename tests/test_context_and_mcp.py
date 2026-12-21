"""Tests for context retrieval, 10-check harness rules, eval --min-score, and MCP server."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

from agents.test_writer import GeneratedTestFile, TestWriterAgentOutput
from evals.score import main as evals_main
from manager.context_retriever import (
    DellEnterpriseConfig,
    describe_enterprise_readiness,
    retrieve_context_bundle,
)
from manager.products import load_product
from manager.test_writer_eval import evaluate_test_writer_output
from mcp_server.server import get_tool_definitions, handle_rpc_request
from models.contracts import HandoffNote, SourcedItem
from models.runlog import FeedbackRecord, RunRecord, RunStatus, VerdictType
from runlog.store import SqliteRunLogStore


def test_context_retriever_ranks_relevant_sections_and_feedback(tmp_path: Path) -> None:
    store = SqliteRunLogStore(tmp_path / "ctx.db")
    store.create_run(
        RunRecord(
            run_id="r1",
            status=RunStatus.FAILED,
            repo_ref="dell/client@111",
            product_id="dell_windows_template",
            started_at=datetime.now(UTC),
            error="msiexec exit 1603 during diagnostics install",
        )
    )
    store.record_feedback(
        FeedbackRecord(
            run_id="r1",
            test_id="tests/test_diagnostics.py::test_scan",
            verdict=VerdictType.FLAKY,
            notes="Diagnostics window needs extra wait",
            recorded_by="qa-lead",
            recorded_at=datetime.now(UTC),
        )
    )

    notes_map = {
        "notes/test_conventions.md": "## Rules\nAlways use pytest and pywinauto.",
        "notes/unrelated.md": "## Kitchen\nCoffee machine status notes.",
        "products/dell/app_layout.md": "## Diagnostics\nDiagnosticsView has StartScanButton.",
    }
    bundle = retrieve_context_bundle(
        query="DiagnosticsView StartScanButton msiexec",
        notes_map=notes_map,
        store=store,
        max_chars=2500,
        enterprise_config=DellEnterpriseConfig(
            jira_url="https://jira.internal",
            has_auth_token=True,
        ),
    )
    sources = [s.source for s in bundle.snippets]
    assert "notes/test_conventions.md" in sources
    assert "products/dell/app_layout.md" in sources
    assert "runlog:feedback/r1" in sources
    assert "enterprise:jira" in sources
    assert "notes/unrelated.md" not in sources
    assert "jira" in bundle.connectors_active

    readiness = describe_enterprise_readiness()
    assert "dell_connectors" in readiness


def test_scorecard_flags_unfilled_placeholders_and_hardcoded_secrets() -> None:
    out = TestWriterAgentOutput(
        generated_files=[
            GeneratedTestFile(
                path="tests/test_<feature_name>.py",
                content=(
                    "import requests\n"
                    "api_key = 'supersecretvalue1234'\n"
                    "def test_dispatch() -> None:\n"
                    "    resp = requests.get('http://localhost/dispatch')\n"
                    "    assert resp.status_code == 200\n"
                ),
                target_type="api",
                rationale="Check dispatch route.",
            )
        ],
        plan_summary="Check dispatch route.",
        handoff=HandoffNote(
            from_step="write_tests",
            what_was_done=[SourcedItem(text="Drafted test", source="git:abc")],
            why=[SourcedItem(text="Cover route", source="notes/test_conventions.md")],
        ),
    )
    card = evaluate_test_writer_output(out, diff_text="+ dispatch route")
    by_name = {c.name: c.passed for c in card.checks}
    assert by_name["no_unfilled_placeholders"] is False
    assert by_name["no_hardcoded_secrets"] is False


def test_dell_template_loads_and_mcp_server_handles_read_only_tools(tmp_path: Path) -> None:
    prod = load_product("dell_windows_template")
    assert prod.product_type == "desktop"
    assert prod.require_human_approval is True
    assert "pywinauto" in prod.test_stack

    store = SqliteRunLogStore(tmp_path / "mcp.db")
    init_resp = handle_rpc_request({"jsonrpc": "2.0", "id": 1, "method": "initialize"})
    assert init_resp is not None and init_resp["result"]["serverInfo"]["name"] == "testmate-mcp"

    assert (
        handle_rpc_request({"jsonrpc": "2.0", "method": "notifications/initialized"}) is None
    )

    list_resp = handle_rpc_request({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
    assert list_resp is not None
    names = {t["name"] for t in get_tool_definitions()}
    assert {
        "testmate_list_products",
        "testmate_retrieve_context",
        "testmate_enterprise_readiness",
        "testmate_run_benchmarks",
    }.issubset(names)

    call_resp = handle_rpc_request(
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {"name": "testmate_run_benchmarks", "arguments": {}},
        },
        store=store,
    )
    assert call_resp is not None and call_resp["result"]["isError"] is False
    bench = json.loads(call_resp["result"]["content"][0]["text"])
    assert bench["passed_cases"] == 5
    assert bench["average_score"] == 1.0

    # Ensure --min-score fails cleanly when threshold exceeds score (no crash).
    assert evals_main(["--mode", "mock", "--min-score", "1.0"]) == 0
    assert evals_main(["--mode", "mock", "--min-score", "1.01"]) == 1
