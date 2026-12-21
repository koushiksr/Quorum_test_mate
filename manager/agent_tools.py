"""Strictly read-only LangChain tools for bounded ReAct specialist agents.

Hard Rule 3: Agents never run tests, shell commands, or mutate repo files.
Every tool here only reads scoped data or runs AST/policy validation.
"""

from __future__ import annotations

import ast
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

from langchain_core.tools import BaseTool, tool

from agents.test_writer import GeneratedTestFile, TestWriterAgentOutput
from manager.test_writer_eval import evaluate_test_writer_output, format_scorecard
from models.contracts import HandoffNote, SourcedItem
from runlog.store import RunLogStore

_SKIP_DIRS = {".git", ".venv", "__pycache__", "node_modules", ".pytest_cache", ".ruff_cache"}


def _record_tool(
    trace_log: list[dict[str, Any]],
    agent: str,
    tool_name: str,
    tool_input: str,
    result: str,
) -> str:
    trace_log.append(
        {
            "agent": agent,
            "tool": tool_name,
            "input": tool_input[:200],
            "preview": result[:240],
        }
    )
    return result


def build_writer_tools(
    *,
    repo_dir: Path | None,
    notes_map: dict[str, str],
    trace_log: list[dict[str, Any]],
) -> list[BaseTool]:
    """Read-only inspection and AST/policy check tools for the Test Writer ReAct agent."""

    @tool
    def read_product_notes(note_name: str = "") -> str:
        """Read Markdown product/convention notes. Leave note_name empty to list available notes."""
        if not note_name:
            res = "Available notes: " + ", ".join(sorted(notes_map.keys()))
            return _record_tool(trace_log, "write_tests", "read_product_notes", "", res)
        for key, body in notes_map.items():
            if note_name.lower() in key.lower():
                res = f"=== {key} ===\n{body[:3000]}"
                return _record_tool(trace_log, "write_tests", "read_product_notes", note_name, res)
        res = f"No note matched '{note_name}'. Available: {', '.join(sorted(notes_map.keys()))}"
        return _record_tool(trace_log, "write_tests", "read_product_notes", note_name, res)

    @tool
    def read_repo_file(relative_path: str) -> str:
        """Read a UTF-8 file inside the target repository (read-only, max 4000 chars)."""
        res = _safe_read_file(repo_dir, relative_path)
        return _record_tool(trace_log, "write_tests", "read_repo_file", relative_path, res)

    @tool
    def search_repo(query: str) -> str:
        """Search text across source files inside the target repository (max 15 hits)."""
        res = _safe_search_repo(repo_dir, query)
        return _record_tool(trace_log, "write_tests", "search_repo", query, res)

    @tool
    def validate_pytest_syntax(code: str) -> str:
        """Parse candidate Python test code with AST (never executes it)."""
        try:
            tree = ast.parse(code)
            funcs = [
                n.name
                for n in ast.walk(tree)
                if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
                and n.name.startswith("test_")
            ]
            res = f"OK: valid Python syntax. test functions: {funcs}"
        except SyntaxError as exc:
            res = f"SYNTAX ERROR line {exc.lineno}: {exc.msg}"
        return _record_tool(trace_log, "write_tests", "validate_pytest_syntax", code[:60], res)

    @tool
    def check_test_policy(code: str, path: str, target_type: str = "api") -> str:
        """Check candidate pytest code against stack rules (no Playwright, real asserts)."""
        res = _score_snippet(code=code, path=path, target_type=target_type, diff_text="")
        return _record_tool(trace_log, "write_tests", "check_test_policy", path, res)

    return [
        read_product_notes,
        read_repo_file,
        search_repo,
        validate_pytest_syntax,
        check_test_policy,
    ]


def build_reviewer_tools(
    *,
    repo_dir: Path | None,
    notes_map: dict[str, str],
    diff_text: str,
    trace_log: list[dict[str, Any]],
) -> list[BaseTool]:
    """Read-only verification tools for the Test Reviewer ReAct agent."""

    @tool
    def read_product_notes(note_name: str = "") -> str:
        """Read Markdown product/convention notes."""
        if not note_name:
            res = "Available notes: " + ", ".join(sorted(notes_map.keys()))
            return _record_tool(trace_log, "review_tests", "read_product_notes", "", res)
        for key, body in notes_map.items():
            if note_name.lower() in key.lower():
                res = f"=== {key} ===\n{body[:3000]}"
                return _record_tool(
                    trace_log, "review_tests", "read_product_notes", note_name, res
                )
        return _record_tool(
            trace_log, "review_tests", "read_product_notes", note_name, "Note not found."
        )

    @tool
    def read_repo_file(relative_path: str) -> str:
        """Verify selectors, endpoints, or helpers exist inside the target repository."""
        res = _safe_read_file(repo_dir, relative_path)
        return _record_tool(trace_log, "review_tests", "read_repo_file", relative_path, res)

    @tool
    def run_writer_scorecard(code: str, path: str, target_type: str = "api") -> str:
        """Run the deterministic 8-check quality scorecard against a generated test file."""
        res = _score_snippet(code=code, path=path, target_type=target_type, diff_text=diff_text)
        return _record_tool(trace_log, "review_tests", "run_writer_scorecard", path, res)

    return [read_product_notes, read_repo_file, run_writer_scorecard]


def build_analyst_tools(
    *,
    notes_map: dict[str, str],
    log_excerpt: str,
    store: RunLogStore | None,
    trace_log: list[dict[str, Any]],
) -> list[BaseTool]:
    """Read-only history and log inspection tools for the Failure Analyst ReAct agent."""

    @tool
    def read_product_notes(note_name: str = "known_flaky_tests") -> str:
        """Read known flaky tests or product notes."""
        for key, body in notes_map.items():
            if note_name.lower() in key.lower():
                res = f"=== {key} ===\n{body[:3000]}"
                return _record_tool(
                    trace_log, "analyze_failures", "read_product_notes", note_name, res
                )
        return _record_tool(
            trace_log,
            "analyze_failures",
            "read_product_notes",
            note_name,
            "Available: " + ", ".join(sorted(notes_map.keys())),
        )

    @tool
    def query_past_runs(limit: int = 5) -> str:
        """Look up recent Testmate run outcomes from the RunLogStore (read-only)."""
        if store is None:
            res = "RunLogStore is unavailable in this context."
        else:
            runs = store.list_runs(limit=max(1, min(limit, 20)))
            res = json.dumps(
                [
                    {
                        "run_id": r.run_id,
                        "status": r.status.value,
                        "repo_ref": r.repo_ref,
                        "error": (r.error or "")[:120],
                    }
                    for r in runs
                ],
                indent=2,
            )
        return _record_tool(trace_log, "analyze_failures", "query_past_runs", str(limit), res)

    @tool
    def search_jenkins_log(keyword: str) -> str:
        """Search matching lines inside the Jenkins console log excerpt."""
        matches = [
            f"L{idx}: {line}"
            for idx, line in enumerate(log_excerpt.splitlines(), start=1)
            if keyword.lower() in line.lower()
        ][:20]
        res = "\n".join(matches) if matches else f"No lines matched '{keyword}'."
        return _record_tool(trace_log, "analyze_failures", "search_jenkins_log", keyword, res)

    return [read_product_notes, query_past_runs, search_jenkins_log]


def _safe_read_file(repo_dir: Path | None, relative_path: str) -> str:
    if repo_dir is None:
        return "No local repo_dir provided for this run."
    root = repo_dir.resolve()
    target = (root / relative_path).resolve()
    if root not in target.parents and target != root:
        return f"Denied: '{relative_path}' escapes repository root."
    if not target.is_file():
        return f"File not found: '{relative_path}'."
    return target.read_text(encoding="utf-8", errors="replace")[:4000]


def _safe_search_repo(repo_dir: Path | None, query: str) -> str:
    if repo_dir is None:
        return "No local repo_dir provided for this run."
    if not query.strip():
        return "Query must be non-empty."
    root = repo_dir.resolve()
    hits: list[str] = []
    q_low = query.lower()
    for path in sorted(root.rglob("*")):
        if any(part in _SKIP_DIRS for part in path.parts) or not path.is_file():
            continue
        if path.stat().st_size > 200_000:
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        for idx, line in enumerate(text.splitlines(), start=1):
            if q_low in line.lower():
                rel = path.relative_to(root).as_posix()
                hits.append(f"{rel}:{idx}: {line.strip()[:140]}")
                if len(hits) >= 15:
                    return "\n".join(hits)
    return "\n".join(hits) if hits else f"No matches found for '{query}'."


def _score_snippet(*, code: str, path: str, target_type: str, diff_text: str) -> str:
    valid_type = target_type if target_type in {"desktop", "web", "unit", "api"} else "api"
    snapshot = TestWriterAgentOutput(
        generated_files=[
            GeneratedTestFile(
                path=path or "tests/test_candidate.py",
                content=code or " ",
                target_type=valid_type,  # type: ignore[arg-type]
                rationale="Pre-check via read-only tool.",
            )
        ],
        plan_summary="Candidate check",
        handoff=HandoffNote(
            from_step="write_tests",
            what_was_done=[SourcedItem(text="Checked candidate file", source="tool:policy")],
            why=[
                SourcedItem(text="Pre-validate before returning JSON", source="notes:conventions")
            ],
        ),
    )
    scorecard = evaluate_test_writer_output(snapshot, diff_text=diff_text)
    return format_scorecard(scorecard)


ToolFactory = Callable[[], list[BaseTool]]
