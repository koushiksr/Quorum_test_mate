"""Minimal zero-dependency JSON-RPC 2.0 stdio MCP server for Testmate read-only context."""

from __future__ import annotations

import json
import sys
from collections.abc import Callable
from typing import Any

from evals.score import run_evals
from manager.context_retriever import describe_enterprise_readiness, retrieve_context_bundle
from manager.products import list_products, load_product, merge_product_notes
from manager.repo_fetcher import fetch_repo_context
from manager.test_repo_router import build_run_tags, resolve_tests_repo
from runlog.store import SqliteRunLogStore

_PROTOCOL_VERSION = "2024-11-05"

ToolSpec = dict[str, Any]
ToolHandler = Callable[[dict[str, Any]], dict[str, Any]]


def get_tool_definitions() -> list[ToolSpec]:
    """Return MCP tool schemas exposed by Testmate (all strictly read-only)."""
    return [
        {
            "name": "testmate_list_products",
            "description": "List configured product profiles, tags, and independent test repos.",
            "inputSchema": {"type": "object", "properties": {}},
        },
        {
            "name": "testmate_inspect_repo",
            "description": "Auto-detect framework, stack, and latest commit/diff for a repo.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "product_id": {"type": "string"},
                    "repo_url": {"type": "string"},
                    "repo_dir": {"type": "string"},
                },
            },
        },
        {
            "name": "testmate_retrieve_context",
            "description": (
                "Retrieve ranked Team Playbook notes, QA verdicts, and enterprise hooks."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "query": {"type": "string"},
                    "product_id": {"type": "string"},
                    "max_chars": {"type": "integer", "default": 4000},
                },
                "required": ["query"],
            },
        },
        {
            "name": "testmate_list_runs",
            "description": "List recent Testmate Audit Log runs, optionally filtered by tag.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "limit": {"type": "integer", "default": 10},
                    "tag": {"type": "string"},
                },
            },
        },
        {
            "name": "testmate_enterprise_readiness",
            "description": (
                "Show active context retrievers and Dell connector readiness (no secrets)."
            ),
            "inputSchema": {"type": "object", "properties": {}},
        },
        {
            "name": "testmate_run_benchmarks",
            "description": "Run Testmate mock Quality Benchmarks and return the JSON scorecard.",
            "inputSchema": {"type": "object", "properties": {}},
        },
    ]


def call_tool(
    name: str,
    arguments: dict[str, Any] | None = None,
    *,
    store: SqliteRunLogStore | None = None,
) -> dict[str, Any]:
    """Dispatch one read-only MCP tool call and return a JSON-serializable dict."""
    args = arguments or {}
    handlers: dict[str, ToolHandler] = {
        "testmate_list_products": lambda _a: _list_products_tool(),
        "testmate_inspect_repo": _inspect_repo_tool,
        "testmate_retrieve_context": lambda a: _retrieve_context_tool(a, store=store),
        "testmate_list_runs": lambda a: _list_runs_tool(a, store=store),
        "testmate_enterprise_readiness": lambda _a: describe_enterprise_readiness(),
        "testmate_run_benchmarks": lambda _a: run_evals(mode="mock").model_dump(mode="json"),
    }
    handler = handlers.get(name)
    if handler is None:
        raise KeyError(f"Unknown MCP tool: '{name}'")
    return handler(args)


def handle_rpc_request(
    message: dict[str, Any],
    *,
    store: SqliteRunLogStore | None = None,
) -> dict[str, Any] | None:
    """Process one JSON-RPC 2.0 MCP message and return its response dict (or None for notify)."""
    req_id = message.get("id")
    method = str(message.get("method") or "")
    params = message.get("params") or {}

    if req_id is None:
        return None  # Notification (e.g. notifications/initialized).

    if method == "initialize":
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": _PROTOCOL_VERSION,
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "testmate-mcp", "version": "2.0.0"},
            },
        }
    if method == "ping":
        return {"jsonrpc": "2.0", "id": req_id, "result": {}}
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": get_tool_definitions()}}
    if method == "tools/call":
        tool_name = str(params.get("name") or "")
        tool_args = params.get("arguments") or {}
        try:
            payload = call_tool(tool_name, tool_args, store=store)
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [{"type": "text", "text": json.dumps(payload, indent=2)}],
                    "isError": False,
                },
            }
        except Exception as exc:
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [{"type": "text", "text": f"Error: {exc}"}],
                    "isError": True,
                },
            }
    return {
        "jsonrpc": "2.0",
        "id": req_id,
        "error": {"code": -32601, "message": f"Method not found: {method}"},
    }


def _list_products_tool() -> dict[str, Any]:
    items = []
    for product in list_products("products"):
        url, short = resolve_tests_repo(product)
        items.append(
            {
                **product.model_dump(mode="json"),
                "tests_repo": short,
                "tests_repo_url": url,
                "tags": build_run_tags(product),
            }
        )
    return {"products": items}


def _inspect_repo_tool(args: dict[str, Any]) -> dict[str, Any]:
    pid = args.get("product_id")
    product = load_product(str(pid), products_dir="products") if pid else None
    ctx = fetch_repo_context(
        product=product,
        repo_url=args.get("repo_url"),
        repo_dir=args.get("repo_dir"),
    )
    return ctx.model_dump(mode="json")


def _retrieve_context_tool(
    args: dict[str, Any],
    *,
    store: SqliteRunLogStore | None,
) -> dict[str, Any]:
    query = str(args.get("query") or "")
    pid = args.get("product_id")
    product = load_product(str(pid), products_dir="products") if pid else None
    notes_map = merge_product_notes(product, shared_notes_dir="notes")
    active_store = store or SqliteRunLogStore()
    max_chars = max(500, min(int(args.get("max_chars") or 4000), 12000))
    bundle = retrieve_context_bundle(
        query=query,
        notes_map=notes_map,
        store=active_store,
        max_chars=max_chars,
    )
    return bundle.model_dump(mode="json")


def _list_runs_tool(
    args: dict[str, Any],
    *,
    store: SqliteRunLogStore | None,
) -> dict[str, Any]:
    active_store = store or SqliteRunLogStore()
    limit = max(1, min(int(args.get("limit") or 10), 50))
    tag = args.get("tag")
    runs = active_store.list_runs(limit=limit, tag=str(tag) if tag else None)
    return {"runs": [r.model_dump(mode="json") for r in runs]}


def main() -> int:
    """Serve read-only Testmate MCP tools over stdio (one JSON-RPC object per line)."""
    store = SqliteRunLogStore()
    for line in sys.stdin:
        raw = line.strip()
        if not raw:
            continue
        try:
            message = json.loads(raw)
        except json.JSONDecodeError as exc:
            err = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": str(exc)}}
            sys.stdout.write(json.dumps(err) + "\n")
            sys.stdout.flush()
            continue
        response = handle_rpc_request(message, store=store)
        if response is not None:
            sys.stdout.write(json.dumps(response) + "\n")
            sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
