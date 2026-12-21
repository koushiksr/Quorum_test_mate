"""Scoring CLI over evals/cases so every prompt or model change can be measured."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any, Literal

from dotenv import load_dotenv
from pydantic import BaseModel, ConfigDict, Field

from agents.failure_analyst import FailureAnalystAgentInput, FailureAnalystAgentOutput
from agents.test_reviewer import TestReviewerAgentInput, TestReviewerAgentOutput
from agents.test_writer import TestWriterAgentInput, TestWriterAgentOutput
from manager.agent_steps import (
    AgentRuntime,
    AgentStrategy,
    live_analyze_failures,
    live_review_tests,
    live_write_tests,
)
from manager.notes import load_notes
from manager.products import load_product, merge_product_notes
from manager.test_writer_eval import evaluate_test_writer_output


class CaseScore(BaseModel):
    """Score produced for one golden evaluation case."""

    model_config = ConfigDict(extra="forbid")

    case_id: str
    agent: str
    passed: bool
    score: float = Field(ge=0.0, le=1.0)
    details: list[str] = Field(default_factory=list)


class EvalReport(BaseModel):
    """Aggregate report across all cases in evals/cases."""

    model_config = ConfigDict(extra="forbid")

    mode: Literal["mock", "live"]
    agent_strategy: str = "auto"
    prompt_version: str = "latest"
    passed_cases: int = Field(ge=0)
    total_cases: int = Field(ge=0)
    average_score: float = Field(ge=0.0, le=1.0)
    cases: list[CaseScore]


def run_evals(
    *,
    cases_dir: str | Path = "evals/cases",
    mode: Literal["mock", "live"] = "mock",
    runtime: AgentRuntime | None = None,
    notes_dir: str | Path = "notes",
    agent_strategy: AgentStrategy | None = None,
    prompt_version: str | None = None,
    product_id: str | None = None,
) -> EvalReport:
    """Load golden cases, score agent outputs (baseline mock or live LLM), and summarize."""
    case_files = sorted(Path(cases_dir).glob("*.json"))
    product = load_product(product_id) if product_id else None
    if runtime is None:
        kwargs: dict[str, Any] = {"notes_dir": Path(notes_dir), "product": product}
        if agent_strategy is not None:
            kwargs["agent_strategy"] = agent_strategy
        if prompt_version is not None:
            kwargs["prompt_version"] = prompt_version
        active_runtime = AgentRuntime(**kwargs)
    else:
        active_runtime = runtime
        if agent_strategy is not None:
            active_runtime.agent_strategy = agent_strategy
        if prompt_version is not None:
            active_runtime.prompt_version = prompt_version
        if product is not None:
            active_runtime.product = product

    if active_runtime.product is not None:
        notes_map = merge_product_notes(active_runtime.product, shared_notes_dir=notes_dir)
    else:
        notes_map, _ = load_notes(notes_dir=notes_dir)

    results: list[CaseScore] = []
    for path in case_files:
        data = json.loads(path.read_text(encoding="utf-8"))
        agent = data["agent"]
        if agent == "test_writer":
            results.append(_score_writer_case(data, mode, active_runtime, notes_map))
        elif agent == "test_reviewer":
            results.append(_score_reviewer_case(data, mode, active_runtime, notes_map))
        elif agent == "failure_analyst":
            results.append(_score_analyst_case(data, mode, active_runtime, notes_map))
        else:
            raise ValueError(f"Unsupported eval agent '{agent}' in {path}")

    passed = sum(1 for r in results if r.passed)
    avg = round(sum(r.score for r in results) / len(results), 4) if results else 0.0
    return EvalReport(
        mode=mode,
        agent_strategy=active_runtime.agent_strategy,
        prompt_version=active_runtime.prompt_version,
        passed_cases=passed,
        total_cases=len(results),
        average_score=avg,
        cases=results,
    )


def _score_writer_case(
    data: dict[str, Any],
    mode: Literal["mock", "live"],
    runtime: AgentRuntime,
    notes_map: dict[str, str],
) -> CaseScore:
    inp = TestWriterAgentInput.model_validate({**data["input"], "notes": notes_map})
    if mode == "mock":
        out = TestWriterAgentOutput.model_validate(data["baseline_output"])
    else:
        raw = live_write_tests(inp, runtime)
        out = TestWriterAgentOutput.model_validate(raw)

    scorecard = evaluate_test_writer_output(out, diff_text=inp.diff_text)
    expected = data["expected"]
    haystack = " ".join(
        [out.plan_summary, *(f"{f.path} {f.content} {f.rationale}" for f in out.generated_files)]
    ).lower()

    missing = [term for term in expected.get("must_contain", []) if term.lower() not in haystack]
    forbidden = [
        term for term in expected.get("must_not_contain", []) if term.lower() in haystack
    ]
    details = [f"scorecard {scorecard.passed_count}/{scorecard.total_count}"]
    if missing:
        details.append(f"missing: {', '.join(missing)}")
    if forbidden:
        details.append(f"forbidden: {', '.join(forbidden)}")

    total_checks = scorecard.total_count + 2
    earned = (
        scorecard.passed_count
        + (1 if not missing else 0)
        + (1 if not forbidden else 0)
    )
    score = round(earned / total_checks, 4)
    return CaseScore(
        case_id=data["case_id"],
        agent="test_writer",
        passed=earned == total_checks,
        score=score,
        details=details,
    )


def _score_reviewer_case(
    data: dict[str, Any],
    mode: Literal["mock", "live"],
    runtime: AgentRuntime,
    notes_map: dict[str, str],
) -> CaseScore:
    inp = TestReviewerAgentInput.model_validate({**data["input"], "notes": notes_map})
    if mode == "mock":
        out = TestReviewerAgentOutput.model_validate(data["baseline_output"])
    else:
        raw = live_review_tests(inp, runtime)
        out = TestReviewerAgentOutput.model_validate(raw)

    expected = data["expected"]
    checks = 2
    earned = 0
    details: list[str] = []

    if out.approved == expected["approved"]:
        earned += 1
    else:
        details.append(f"approved={out.approved} (expected {expected['approved']})")

    issue_blob = " ".join(f"{i.issue} {i.suggested_fix}" for i in out.fix_list).lower()
    missing = [term for term in expected.get("must_flag", []) if term.lower() not in issue_blob]
    if not missing:
        earned += 1
    else:
        details.append(f"missing flagged terms: {', '.join(missing)}")

    if not details:
        details.append("all expected reviewer checks passed")
    return CaseScore(
        case_id=data["case_id"],
        agent="test_reviewer",
        passed=earned == checks,
        score=round(earned / checks, 4),
        details=details,
    )


def _score_analyst_case(
    data: dict[str, Any],
    mode: Literal["mock", "live"],
    runtime: AgentRuntime,
    notes_map: dict[str, str],
) -> CaseScore:
    inp = FailureAnalystAgentInput.model_validate({**data["input"], "notes": notes_map})
    if mode == "mock":
        out = FailureAnalystAgentOutput.model_validate(data["baseline_output"])
    else:
        raw = live_analyze_failures(inp, runtime)
        out = FailureAnalystAgentOutput.model_validate(raw)

    expected = data["expected"]
    checks = 0
    passed = 0
    details: list[str] = []

    checks += 1
    if out.environment_ok == expected["environment_ok"]:
        passed += 1
    else:
        details.append(
            f"environment_ok={out.environment_ok} (expected {expected['environment_ok']})"
        )

    actual_cats = {g.category for g in out.failure_groups}
    expected_cats = set(expected.get("expected_categories", []))
    checks += 1
    if expected_cats.issubset(actual_cats):
        passed += 1
    else:
        details.append(f"missing categories: {sorted(expected_cats - actual_cats)}")

    actual_flaky = set(out.flaky_tests)
    expected_flaky = set(expected.get("expected_flaky_tests", []))
    checks += 1
    if expected_flaky.issubset(actual_flaky):
        passed += 1
    else:
        details.append(f"missing flaky tests: {sorted(expected_flaky - actual_flaky)}")

    if not details:
        details.append("all expected analyst checks passed")
    return CaseScore(
        case_id=data["case_id"],
        agent="failure_analyst",
        passed=passed == checks,
        score=round(passed / checks, 4),
        details=details,
    )


def build_parser() -> argparse.ArgumentParser:
    """Create the argument parser for running Testmate agent evals."""
    parser = argparse.ArgumentParser(
        prog="testmate-evals",
        description="Score Testmate specialist agents against golden cases in evals/cases/.",
    )
    parser.add_argument(
        "--mode",
        choices=("mock", "live"),
        default="mock",
        help="Score baseline_output (mock) or call configured LLM models (live).",
    )
    parser.add_argument("--cases-dir", default="evals/cases", help="Directory of eval JSON cases.")
    parser.add_argument("--notes-dir", default="notes", help="Markdown memory notes folder.")
    parser.add_argument(
        "--agent-strategy",
        choices=("auto", "react", "single_shot"),
        default=None,
        help="Specialist execution strategy (auto, react, or single_shot).",
    )
    parser.add_argument(
        "--prompt-version",
        default=None,
        help="External prompt version to evaluate (e.g. v1, v2, latest).",
    )
    parser.add_argument(
        "--product",
        default=None,
        help="Optional product profile ID under products/ to merge product notes.",
    )
    parser.add_argument(
        "--min-score",
        type=float,
        default=None,
        help="Optional CI regression gate: exit 1 if average_score is below this threshold.",
    )
    parser.add_argument("--json", action="store_true", dest="as_json", help="Output JSON report.")
    return parser


def main(argv: list[str] | None = None) -> int:
    """Execute the eval scoring CLI and exit 0 only when all cases pass."""
    load_dotenv()
    parser = build_parser()
    args = parser.parse_args(argv)
    report = run_evals(
        cases_dir=args.cases_dir,
        mode=args.mode,
        notes_dir=args.notes_dir,
        agent_strategy=args.agent_strategy,
        prompt_version=args.prompt_version,
        product_id=args.product,
    )

    gate_failed = args.min_score is not None and report.average_score < args.min_score
    passed_ok = report.passed_cases == report.total_cases and not gate_failed

    if args.as_json:
        print(report.model_dump_json(indent=2))
        return 0 if passed_ok else 1

    print(
        f"Evals ({report.mode}): {report.passed_cases}/{report.total_cases} cases passed "
        f"(avg score: {report.average_score:.2f}, strategy={report.agent_strategy}, "
        f"prompt={report.prompt_version})"
    )
    for case in report.cases:
        badge = "[PASS]" if case.passed else "[FAIL]"
        print(f"  {badge} {case.case_id:<28} ({case.agent}) score={case.score:.2f}")
        for detail in case.details:
            print(f"         - {detail}")
    if gate_failed:
        print(
            f"Regression gate failed: {report.average_score:.2f} < min_score {args.min_score:.2f}"
        )
    return 0 if passed_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
