"""Scoring CLI over evals/cases so every prompt or model change can be measured."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from agents.failure_analyst import FailureAnalystAgentInput, FailureAnalystAgentOutput
from agents.test_writer import TestWriterAgentInput, TestWriterAgentOutput
from manager.agent_steps import AgentRuntime, live_analyze_failures, live_write_tests
from manager.notes import load_notes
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
) -> EvalReport:
    """Load golden cases, score agent outputs (baseline mock or live LLM), and summarize."""
    case_files = sorted(Path(cases_dir).glob("*.json"))
    active_runtime = runtime or AgentRuntime(notes_dir=Path(notes_dir))
    notes_map, _ = load_notes(notes_dir=notes_dir)

    results: list[CaseScore] = []
    for path in case_files:
        data = json.loads(path.read_text(encoding="utf-8"))
        agent = data["agent"]
        if agent == "test_writer":
            results.append(_score_writer_case(data, mode, active_runtime, notes_map))
        elif agent == "failure_analyst":
            results.append(_score_analyst_case(data, mode, active_runtime, notes_map))
        else:
            raise ValueError(f"Unsupported eval agent '{agent}' in {path}")

    passed = sum(1 for r in results if r.passed)
    avg = round(sum(r.score for r in results) / len(results), 4) if results else 0.0
    return EvalReport(
        mode=mode,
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
    parser.add_argument("--json", action="store_true", dest="as_json", help="Output JSON report.")
    return parser


def main(argv: list[str] | None = None) -> int:
    """Execute the eval scoring CLI and exit 0 only when all cases pass."""
    parser = build_parser()
    args = parser.parse_args(argv)
    report = run_evals(cases_dir=args.cases_dir, mode=args.mode, notes_dir=args.notes_dir)

    if args.as_json:
        print(report.model_dump_json(indent=2))
        return 0 if report.passed_cases == report.total_cases else 1

    print(
        f"Evals ({report.mode}): {report.passed_cases}/{report.total_cases} cases passed "
        f"(avg score: {report.average_score:.2f})"
    )
    for case in report.cases:
        badge = "[PASS]" if case.passed else "[FAIL]"
        print(f"  {badge} {case.case_id:<28} ({case.agent}) score={case.score:.2f}")
        for detail in case.details:
            print(f"         - {detail}")
    return 0 if report.passed_cases == report.total_cases else 1


if __name__ == "__main__":
    raise SystemExit(main())
