"""Deterministic, read-only quality scorecard for evaluating test_writer outputs."""

from __future__ import annotations

import ast
import re

from pydantic import BaseModel, ConfigDict, Field

from agents.test_writer import GeneratedTestFile, TestWriterAgentOutput

_PLAYWRIGHT_RE = re.compile(r"\bplaywright\b", re.IGNORECASE)
_DIFF_FILE_RE = re.compile(r"^diff --git a/(.+?) b/(.+?)$", re.MULTILINE)
_TOKEN_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]{3,}")
_PLACEHOLDER_PATH_RE = re.compile(r"<[A-Za-z_][A-Za-z0-9_.\- ]*>")
_PLACEHOLDER_CONTENT_RE = re.compile(
    r"<(?:feature_name|your_[a-z0-9_]+|replace_[a-z0-9_]+|placeholder|endpoint|selector|"
    r"automation_id|api_key|url)>",
    re.IGNORECASE,
)
_SECRET_PATTERNS = (
    re.compile(r"lsv2_[a-z]{2}_[A-Za-z0-9_]{12,}"),
    re.compile(r"gh[opsu]_[A-Za-z0-9]{20,}"),
    re.compile(r"sk-[A-Za-z0-9]{20,}"),
    re.compile(r"AIza[A-Za-z0-9_-]{20,}"),
    re.compile(
        r"""(?i)\b(?:api_key|password|secret|access_token)\s*=\s*["'][^"']{8,}["']"""
    ),
)
_STOP_WORDS = frozenset(
    {
        "const",
        "await",
        "return",
        "async",
        "function",
        "import",
        "export",
        "from",
        "true",
        "false",
        "none",
        "null",
        "this",
        "with",
        "that",
        "have",
        "style",
        "font",
        "color",
        "padding",
        "margin",
        "border",
        "radius",
        "width",
        "size",
        "solid",
        "display",
        "block",
        "table",
        "class",
        "html",
        "https",
        "route",
    }
)


class EvalCheck(BaseModel):
    """Single pass/fail check inside a Test Writer evaluation scorecard."""

    model_config = ConfigDict(extra="forbid")

    name: str
    passed: bool
    detail: str


class TestWriterScorecard(BaseModel):
    """Objective quality summary for one test_writer output (zero LLM calls)."""

    model_config = ConfigDict(extra="forbid")

    passed_count: int = Field(ge=0)
    total_count: int = Field(ge=1)
    checks: list[EvalCheck]


def evaluate_test_writer_output(
    output: TestWriterAgentOutput,
    *,
    diff_text: str,
) -> TestWriterScorecard:
    """Grade one validated TestWriterAgentOutput on 10 deterministic harness checks."""
    files = output.generated_files
    parsed_trees: list[ast.Module] = []
    syntax_errors: list[str] = []
    for item in files:
        try:
            parsed_trees.append(ast.parse(item.content, filename=item.path))
        except SyntaxError as exc:
            syntax_errors.append(f"{item.path}: line {exc.lineno}: {exc.msg}")

    checks = [
        EvalCheck(
            name="valid_python_syntax",
            passed=not syntax_errors,
            detail="all files parse cleanly" if not syntax_errors else "; ".join(syntax_errors),
        ),
        _check_test_functions(parsed_trees),
        _check_real_assertions(parsed_trees),
        _check_no_playwright(files),
        _check_no_runner_calls(parsed_trees),
        _check_stack_matches_target(files),
        _check_diff_grounded(output, diff_text),
        _check_handoff_sourced(output),
        _check_no_unfilled_placeholders(files),
        _check_no_hardcoded_secrets(files),
    ]
    passed = sum(1 for c in checks if c.passed)
    return TestWriterScorecard(passed_count=passed, total_count=len(checks), checks=checks)


def format_scorecard(scorecard: TestWriterScorecard) -> str:
    """Render the scorecard as a compact human-readable block."""
    lines = [f"Test Writer Scorecard: {scorecard.passed_count}/{scorecard.total_count} passed"]
    for check in scorecard.checks:
        badge = "[PASS]" if check.passed else "[FAIL]"
        lines.append(f"  {badge} {check.name:<22} {check.detail}")
    return "\n".join(lines)


def _check_test_functions(trees: list[ast.Module]) -> EvalCheck:
    names = [
        node.name
        for tree in trees
        for node in ast.walk(tree)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        and node.name.startswith("test_")
    ]
    real_names = [name for name in names if name != "test_example"]
    if real_names:
        return EvalCheck(
            name="has_test_functions",
            passed=True,
            detail=", ".join(real_names[:4]),
        )
    if names:
        return EvalCheck(
            name="has_test_functions",
            passed=False,
            detail="only placeholder test_example found",
        )
    return EvalCheck(
        name="has_test_functions",
        passed=False,
        detail="no def test_* functions found",
    )


def _check_real_assertions(trees: list[ast.Module]) -> EvalCheck:
    real = 0
    trivial = 0
    for tree in trees:
        for node in ast.walk(tree):
            if not isinstance(node, ast.Assert):
                continue
            if _is_trivial_assert(node.test):
                trivial += 1
            else:
                real += 1
    if real > 0:
        return EvalCheck(
            name="has_real_assertions",
            passed=True,
            detail=f"{real} substantive assert(s) ({trivial} trivial)",
        )
    detail = f"only {trivial} trivial assert(s)" if trivial else "no assert statements found"
    return EvalCheck(name="has_real_assertions", passed=False, detail=detail)


def _is_trivial_assert(expr: ast.expr) -> bool:
    if isinstance(expr, ast.Constant) and isinstance(expr.value, bool):
        return True
    if (
        isinstance(expr, ast.Compare)
        and len(expr.ops) == 1
        and len(expr.comparators) == 1
        and ast.dump(expr.left) == ast.dump(expr.comparators[0])
    ):
        return True
    return False


def _check_no_playwright(files: list[GeneratedTestFile]) -> EvalCheck:
    hits = [f.path for f in files if _PLAYWRIGHT_RE.search(f.content)]
    return EvalCheck(
        name="no_playwright",
        passed=not hits,
        detail="clean" if not hits else f"Playwright referenced in: {', '.join(hits)}",
    )


def _check_no_runner_calls(trees: list[ast.Module]) -> EvalCheck:
    bad: list[str] = []
    for tree in trees:
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                bad.extend(a.name for a in node.names if a.name == "subprocess")
            elif isinstance(node, ast.ImportFrom) and node.module == "subprocess":
                bad.append("subprocess")
            elif (
                isinstance(node, ast.Attribute)
                and isinstance(node.value, ast.Name)
                and node.value.id == "os"
                and node.attr == "system"
            ):
                bad.append("os.system")
    return EvalCheck(
        name="no_test_runner_calls",
        passed=not bad,
        detail="clean" if not bad else f"forbidden runner import/call: {', '.join(set(bad))}",
    )


def _check_stack_matches_target(files: list[GeneratedTestFile]) -> EvalCheck:
    issues: list[str] = []
    for item in files:
        lower = item.content.lower()
        if item.target_type == "web" and "selenium" not in lower:
            issues.append(f"{item.path} (web without selenium)")
        elif item.target_type == "desktop" and "pywinauto" not in lower:
            issues.append(f"{item.path} (desktop without pywinauto)")
        elif item.target_type == "api" and not any(
            lib in lower for lib in ("requests", "httpx", "urllib")
        ):
            issues.append(f"{item.path} (api without requests/httpx/urllib)")
    return EvalCheck(
        name="stack_matches_target",
        passed=not issues,
        detail="matches target_type" if not issues else "; ".join(issues),
    )


def _check_diff_grounded(output: TestWriterAgentOutput, diff_text: str) -> EvalCheck:
    diff_terms = _extract_diff_terms(diff_text)
    haystack = " ".join(
        [
            output.plan_summary,
            *(
                f"{f.path} {f.content} {f.rationale}"
                for f in output.generated_files
            ),
        ]
    ).lower()
    matched = sorted(term for term in diff_terms if term in haystack)
    passed = len(matched) >= 2 or (len(diff_terms) == 1 and len(matched) == 1)
    detail = (
        f"matched: {', '.join(matched[:5])}"
        if matched
        else "no identifiers or route terms from diff found"
    )
    return EvalCheck(name="diff_grounded", passed=passed, detail=detail)


def _extract_diff_terms(diff_text: str) -> set[str]:
    terms: set[str] = set()
    for match in _DIFF_FILE_RE.finditer(diff_text):
        for segment in match.group(2).replace("/", " ").replace(".", " ").split("-"):
            for tok in _TOKEN_RE.findall(segment):
                low = tok.lower()
                if low not in _STOP_WORDS:
                    terms.add(low)
    for line in diff_text.splitlines():
        if line.startswith(("+", "-")) and not line.startswith(("+++", "---")):
            for tok in _TOKEN_RE.findall(line):
                low = tok.lower()
                if low not in _STOP_WORDS:
                    terms.add(low)
    return terms


def _check_handoff_sourced(output: TestWriterAgentOutput) -> EvalCheck:
    items = [*output.handoff.what_was_done, *output.handoff.why]
    bad = [
        item.source
        for item in items
        if "<" in item.source or ">" in item.source or "<" in item.text
    ]
    return EvalCheck(
        name="handoff_sourced",
        passed=not bad,
        detail="concrete sources recorded" if not bad else "contains unfilled <...> placeholders",
    )


def _check_no_unfilled_placeholders(files: list[GeneratedTestFile]) -> EvalCheck:
    hits: list[str] = []
    for item in files:
        if _PLACEHOLDER_PATH_RE.search(item.path):
            hits.append(f"path:{item.path}")
        if _PLACEHOLDER_CONTENT_RE.search(item.content):
            hits.append(f"content:{item.path}")
    return EvalCheck(
        name="no_unfilled_placeholders",
        passed=not hits,
        detail="clean" if not hits else f"unfilled placeholder in: {', '.join(hits)}",
    )


def _check_no_hardcoded_secrets(files: list[GeneratedTestFile]) -> EvalCheck:
    hits: list[str] = []
    for item in files:
        if any(pattern.search(item.content) for pattern in _SECRET_PATTERNS):
            hits.append(item.path)
    return EvalCheck(
        name="no_hardcoded_secrets",
        passed=not hits,
        detail="clean" if not hits else f"possible hardcoded secret in: {', '.join(hits)}",
    )
