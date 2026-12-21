"""Plain-code LangGraph orchestrator connecting all four specialists with a fix loop."""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal, TypedDict

from langgraph.graph import END, START, StateGraph
from langsmith import traceable, tracing_context
from pydantic import BaseModel

from agents.failure_analyst import FailureAnalystAgentInput, FailureAnalystAgentOutput
from agents.report_writer import ReportWriterAgentInput, ReportWriterAgentOutput
from agents.test_reviewer import TestReviewerAgentInput, TestReviewerAgentOutput
from agents.test_writer import TestWriterAgentInput, TestWriterAgentOutput
from manager.agent_steps import (
    AgentRuntime,
    live_analyze_failures,
    live_review_tests,
    live_run_jenkins,
    live_write_report,
    live_write_tests,
)
from manager.notes import load_notes
from manager.products import merge_product_notes
from manager.retry import RetryPolicy
from manager.runner import StepRunner
from manager.steps import (
    inject_bad_output,
    placeholder_analyze_failures,
    placeholder_review_tests,
    placeholder_run_jenkins,
    placeholder_write_report,
    placeholder_write_tests,
)
from manager.test_repo_router import build_run_tags, resolve_tests_repo
from manager.tracing import build_langgraph_run_config, get_tracing_config
from models.contracts import (
    FailureAnalystInput,
    FailureAnalystOutput,
    FaultInjection,
    JenkinsRunInput,
    JenkinsRunOutput,
    PipelineResult,
    ReportWriterInput,
    ReportWriterOutput,
    RunRequest,
    TestReviewerInput,
    TestReviewerOutput,
    TestWriterInput,
    TestWriterOutput,
)
from models.runlog import RunRecord, RunStatus, StepRecord
from runlog.store import RunLogStore, SqliteRunLogStore, generate_run_id

WorkflowMode = Literal["placeholder", "live"]


class WorkflowState(TypedDict):
    """Mutable state carried across fixed LangGraph nodes and review/fix loops."""

    run_id: str
    request: dict[str, Any]
    fault: dict[str, Any] | None
    mode: str
    step_outputs: dict[str, dict[str, Any]]
    fix_list: list[str]
    review_loops: int
    next_step_order: int
    completed_steps: int
    failed_step: str | None
    error: str | None
    stop_after: str | None


@dataclass(frozen=True)
class StepSpec:
    """Declarative contract and handler binding for one workflow step."""

    order: int
    name: str
    input_model: type[BaseModel]
    output_model: type[BaseModel]
    handler: Callable[[Any, FaultInjection | None], dict[str, Any]]
    build_input: Callable[[WorkflowState], dict[str, Any]]


PIPELINE_STEPS: tuple[str, ...] = (
    "write_tests",
    "review_tests",
    "run_jenkins",
    "analyze_failures",
    "write_report",
)


def _placeholder_specs() -> tuple[StepSpec, ...]:
    return (
        StepSpec(
            order=1,
            name="write_tests",
            input_model=TestWriterInput,
            output_model=TestWriterOutput,
            handler=placeholder_write_tests,
            build_input=lambda s: {
                "run_id": s["run_id"],
                "repo_ref": s["request"]["repo_ref"],
                "diff_text": s["request"]["diff_text"],
                "notes_paths": s["request"]["notes_paths"],
            },
        ),
        StepSpec(
            order=2,
            name="review_tests",
            input_model=TestReviewerInput,
            output_model=TestReviewerOutput,
            handler=placeholder_review_tests,
            build_input=lambda s: {
                "run_id": s["run_id"],
                "generated_files": s["step_outputs"]["write_tests"]["generated_files"],
                "plan_summary": s["step_outputs"]["write_tests"]["plan_summary"],
                "handoff": s["step_outputs"]["write_tests"]["handoff"],
            },
        ),
        StepSpec(
            order=3,
            name="run_jenkins",
            input_model=JenkinsRunInput,
            output_model=JenkinsRunOutput,
            handler=placeholder_run_jenkins,
            build_input=lambda s: {
                "run_id": s["run_id"],
                "approved": s["step_outputs"]["review_tests"]["approved"],
                "test_files": s["step_outputs"]["write_tests"]["generated_files"],
                "handoff": s["step_outputs"]["review_tests"]["handoff"],
            },
        ),
        StepSpec(
            order=4,
            name="analyze_failures",
            input_model=FailureAnalystInput,
            output_model=FailureAnalystOutput,
            handler=placeholder_analyze_failures,
            build_input=lambda s: {
                "run_id": s["run_id"],
                "build_number": s["step_outputs"]["run_jenkins"]["build_number"],
                "environment_ok": s["step_outputs"]["run_jenkins"]["environment_ok"],
                "failed_tests": s["step_outputs"]["run_jenkins"]["failed_tests"],
                "log_excerpt": s["step_outputs"]["run_jenkins"]["log_excerpt"],
                "handoff": s["step_outputs"]["run_jenkins"]["handoff"],
            },
        ),
        StepSpec(
            order=5,
            name="write_report",
            input_model=ReportWriterInput,
            output_model=ReportWriterOutput,
            handler=placeholder_write_report,
            build_input=lambda s: {
                "run_id": s["run_id"],
                "build_number": s["step_outputs"]["run_jenkins"]["build_number"],
                "failure_groups": s["step_outputs"]["analyze_failures"]["failure_groups"],
                "flaky_tests": s["step_outputs"]["analyze_failures"]["flaky_tests"],
                "handoff": s["step_outputs"]["analyze_failures"]["handoff"],
            },
        ),
    )


def _live_specs(runtime: AgentRuntime) -> tuple[StepSpec, ...]:
    def _load_notes_map(state: WorkflowState) -> dict[str, str]:
        notes_paths = state["request"].get("notes_paths") or None
        if runtime.product is not None and not notes_paths:
            return merge_product_notes(runtime.product, shared_notes_dir=runtime.notes_dir)
        notes_map, _ = load_notes(
            notes_dir=runtime.notes_dir,
            notes_paths=notes_paths,
        )
        if runtime.product is not None:
            merged = merge_product_notes(runtime.product, shared_notes_dir=runtime.notes_dir)
            merged.update(notes_map)
            return merged
        return notes_map

    def _writer_input(state: WorkflowState) -> dict[str, Any]:
        prev_review = state["step_outputs"].get("review_tests")
        return {
            "run_id": state["run_id"],
            "repo_ref": state["request"]["repo_ref"],
            "diff_text": state["request"]["diff_text"] or "(empty diff)",
            "notes": _load_notes_map(state),
            "attempt_number": state["review_loops"] + 1,
            "fix_list": state["fix_list"],
            "previous_handoff": prev_review["handoff"] if prev_review else None,
        }

    def _reviewer_input(state: WorkflowState) -> dict[str, Any]:
        writer = state["step_outputs"]["write_tests"]
        return {
            "run_id": state["run_id"],
            "repo_ref": state["request"]["repo_ref"],
            "diff_text": state["request"]["diff_text"] or "(empty diff)",
            "generated_files": writer["generated_files"],
            "plan_summary": writer["plan_summary"],
            "notes": _load_notes_map(state),
            "loop_number": state["review_loops"] + 1,
            "handoff": writer["handoff"],
        }

    def _jenkins_input(state: WorkflowState) -> dict[str, Any]:
        writer = state["step_outputs"]["write_tests"]
        reviewer = state["step_outputs"]["review_tests"]
        return {
            "run_id": state["run_id"],
            "approved": reviewer["approved"],
            "test_files": [f["path"] for f in writer["generated_files"]],
            "handoff": reviewer["handoff"],
        }

    def _analyst_input(state: WorkflowState) -> dict[str, Any]:
        jenkins = state["step_outputs"]["run_jenkins"]
        return {
            "run_id": state["run_id"],
            "build_number": jenkins["build_number"],
            "environment_ok": jenkins["environment_ok"],
            "environment_error": jenkins.get("environment_error"),
            "failures": jenkins.get("failures") or [],
            "log_excerpt": jenkins["log_excerpt"],
            "notes": _load_notes_map(state),
            "handoff": jenkins["handoff"],
        }

    def _report_input(state: WorkflowState) -> dict[str, Any]:
        jenkins = state["step_outputs"]["run_jenkins"]
        analyst = state["step_outputs"]["analyze_failures"]
        return {
            "run_id": state["run_id"],
            "repo_ref": state["request"]["repo_ref"],
            "build_number": jenkins["build_number"],
            "environment_ok": analyst["environment_ok"],
            "total_tests": jenkins["total_tests"],
            "failed_tests": jenkins["failed_tests"],
            "failure_groups": analyst["failure_groups"],
            "flaky_tests": analyst["flaky_tests"],
            "analyst_summary": analyst["summary"],
            "handoff": analyst["handoff"],
        }

    return (
        StepSpec(
            order=1,
            name="write_tests",
            input_model=TestWriterAgentInput,
            output_model=TestWriterAgentOutput,
            handler=lambda inp, _f: live_write_tests(inp, runtime),
            build_input=_writer_input,
        ),
        StepSpec(
            order=2,
            name="review_tests",
            input_model=TestReviewerAgentInput,
            output_model=TestReviewerAgentOutput,
            handler=lambda inp, _f: live_review_tests(inp, runtime),
            build_input=_reviewer_input,
        ),
        StepSpec(
            order=3,
            name="run_jenkins",
            input_model=JenkinsRunInput,
            output_model=JenkinsRunOutput,
            handler=lambda inp, _f: live_run_jenkins(inp, runtime),
            build_input=_jenkins_input,
        ),
        StepSpec(
            order=4,
            name="analyze_failures",
            input_model=FailureAnalystAgentInput,
            output_model=FailureAnalystAgentOutput,
            handler=lambda inp, _f: live_analyze_failures(inp, runtime),
            build_input=_analyst_input,
        ),
        StepSpec(
            order=5,
            name="write_report",
            input_model=ReportWriterAgentInput,
            output_model=ReportWriterAgentOutput,
            handler=lambda inp, _f: live_write_report(inp, runtime),
            build_input=_report_input,
        ),
    )


def build_workflow_graph(
    runner: StepRunner,
    *,
    mode: WorkflowMode = "placeholder",
    runtime: AgentRuntime | None = None,
    max_review_loops: int = 2,
    approval_callback: Callable[[WorkflowState], bool] | None = None,
    init_node: Callable[[WorkflowState], dict[str, Any]] | None = None,
    finalize_node: Callable[[WorkflowState], dict[str, Any]] | None = None,
    input_schema: type[Any] | None = None,
) -> Any:
    """Compile the single LangGraph StateGraph with the write_tests <-> review_tests loop."""
    active_runtime = runtime or AgentRuntime()
    specs = _live_specs(active_runtime) if mode == "live" else _placeholder_specs()
    usage_provider = (lambda: active_runtime.last_usage) if mode == "live" else None

    graph = StateGraph(WorkflowState, input_schema=input_schema)
    if init_node is not None:
        graph.add_node("init_run", init_node)
        graph.add_edge(START, "init_run")
        graph.add_edge("init_run", specs[0].name)
    else:
        graph.add_edge(START, specs[0].name)

    for spec in specs:
        graph.add_node(
            spec.name,
            _make_step_node(
                spec,
                runner,
                max_review_loops=max_review_loops,
                usage_provider=usage_provider,
                approval_callback=approval_callback if spec.name == "review_tests" else None,
            ),
        )

    graph.add_node("record_skipped", _make_skipped_node(runner))
    terminal_target = "finalize_run" if finalize_node is not None else END
    if finalize_node is not None:
        graph.add_node("finalize_run", finalize_node)
        graph.add_edge("finalize_run", END)

    graph.add_conditional_edges(
        "write_tests",
        _route_after_write(terminal_target),
        {
            "review_tests": "review_tests",
            "record_skipped": "record_skipped",
            terminal_target: terminal_target,
        },
    )
    graph.add_conditional_edges(
        "review_tests",
        _route_after_review(max_review_loops, terminal_target),
        {
            "write_tests": "write_tests",
            "run_jenkins": "run_jenkins",
            "record_skipped": "record_skipped",
            terminal_target: terminal_target,
        },
    )
    graph.add_conditional_edges(
        "run_jenkins",
        _route_or_halt("analyze_failures"),
        {"analyze_failures": "analyze_failures", "record_skipped": "record_skipped"},
    )
    graph.add_conditional_edges(
        "analyze_failures",
        _route_or_halt("write_report"),
        {"write_report": "write_report", "record_skipped": "record_skipped"},
    )
    graph.add_conditional_edges(
        "write_report",
        _route_or_halt(terminal_target),
        {terminal_target: terminal_target, "record_skipped": "record_skipped"},
    )
    graph.add_edge("record_skipped", terminal_target)
    return graph.compile()


def get_workflow_mermaid() -> str:
    """Return the Mermaid diagram showing all 5 nodes and the review fix loop."""
    compiled = build_workflow_graph(StepRunner(SqliteRunLogStore(":memory:")))
    return compiled.get_graph().draw_mermaid()


def run_workflow(
    request: RunRequest,
    *,
    mode: WorkflowMode = "placeholder",
    store: RunLogStore | None = None,
    fault: FaultInjection | None = None,
    retry_policy: RetryPolicy | None = None,
    runtime: AgentRuntime | None = None,
    stop_after: str | None = None,
    approval_callback: Callable[[WorkflowState], bool] | None = None,
    on_step: Callable[[StepRecord], None] | None = None,
    run_id: str | None = None,
) -> PipelineResult:
    """Create a run ID, invoke the unified LangGraph workflow, and save full run logs."""
    if fault is not None and fault.step_name not in PIPELINE_STEPS:
        valid = ", ".join(PIPELINE_STEPS)
        raise ValueError(f"Unknown fault step '{fault.step_name}'. Expected one of: {valid}")
    if stop_after is not None and stop_after not in ("write_tests", "review_tests"):
        raise ValueError("stop_after must be 'write_tests', 'review_tests', or None.")

    policy = retry_policy or RetryPolicy()
    run_store = store or SqliteRunLogStore()
    active_runtime = runtime or AgentRuntime()
    if active_runtime.store is None:
        active_runtime.store = run_store
    effective_run_id = run_id or generate_run_id()
    if mode == "live" and active_runtime.generated_dir is None:
        active_runtime.generated_dir = Path(".testmate/generated") / effective_run_id
    run_id = effective_run_id

    started_at = datetime.now(UTC)
    t0 = time.perf_counter()
    _, tests_repo_name = resolve_tests_repo(active_runtime.product)
    run_tags = build_run_tags(active_runtime.product)

    run_store.create_run(
        RunRecord(
            run_id=run_id,
            status=RunStatus.RUNNING,
            trigger=request.trigger,
            repo_ref=request.repo_ref,
            product_id=active_runtime.product.product_id if active_runtime.product else "",
            tags=run_tags,
            tests_repo=tests_repo_name if active_runtime.product else "",
            started_at=started_at,
        )
    )

    runner = StepRunner(run_store, retry_policy=policy, on_step=on_step)
    compiled = build_workflow_graph(
        runner,
        mode=mode,
        runtime=active_runtime,
        max_review_loops=policy.max_review_loops,
        approval_callback=approval_callback,
    )
    trace_cfg = get_tracing_config()
    run_config = build_langgraph_run_config(
        run_id,
        repo_ref=request.repo_ref,
        trigger=request.trigger,
    )

    initial_state: WorkflowState = {
        "run_id": run_id,
        "request": request.model_dump(mode="json"),
        "fault": fault.model_dump(mode="json") if fault else None,
        "mode": mode,
        "step_outputs": {},
        "fix_list": [],
        "review_loops": 0,
        "next_step_order": 1,
        "completed_steps": 0,
        "failed_step": None,
        "error": None,
        "stop_after": stop_after,
    }

    @traceable(name="testmate.workflow", run_type="chain")
    def _invoke_graph(state: WorkflowState) -> WorkflowState:
        return compiled.invoke(state, config=run_config)

    with tracing_context(
        project_name=trace_cfg.project,
        tags=[*run_config["tags"], f"mode:{mode}"],
        metadata=run_config["metadata"],
        enabled=trace_cfg.active,
    ):
        final_state = _invoke_graph(initial_state)

    total_ms = (time.perf_counter() - t0) * 1000.0
    failed_step = final_state["failed_step"]
    error = final_state["error"]
    status = RunStatus.FAILED if failed_step else RunStatus.PASSED

    run_store.finish_run(
        run_id=run_id,
        status=status,
        finished_at=datetime.now(UTC),
        duration_ms=total_ms,
        error=error,
    )
    active_runtime.save_tool_trace(run_id)

    report_out = final_state["step_outputs"].get("write_report")
    report_path = active_runtime.report_path or (
        report_out.get("report_path") if report_out else None
    )
    return PipelineResult(
        run_id=run_id,
        status=status,
        failed_step=failed_step,
        error=error,
        report_path=report_path,
        duration_ms=total_ms,
    )


def _make_step_node(
    spec: StepSpec,
    runner: StepRunner,
    *,
    max_review_loops: int,
    usage_provider: Callable[[], tuple[str | None, int, int, float]] | None,
    approval_callback: Callable[[WorkflowState], bool] | None,
) -> Callable[[WorkflowState], dict[str, Any]]:
    def _node(state: WorkflowState) -> dict[str, Any]:
        fault = FaultInjection.model_validate(state["fault"]) if state["fault"] else None
        raw_input = spec.build_input(state)
        if fault is not None and fault.step_name == spec.name and fault.mode == "handoff":
            raw_input = {"invalid_handoff_payload": True}

        def _call(validated_in: BaseModel) -> dict[str, Any]:
            result = spec.handler(validated_in, fault)
            return inject_bad_output(spec.name, fault, result)

        order = state["next_step_order"]
        output, error = runner.execute(
            run_id=state["run_id"],
            step_order=order,
            step_name=spec.name,
            input_model=spec.input_model,
            output_model=spec.output_model,
            raw_input=raw_input,
            fn=_call,
            usage_provider=usage_provider,
        )
        if error is not None or output is None:
            return {
                "next_step_order": order + 1,
                "completed_steps": max(state["completed_steps"], spec.order),
                "failed_step": spec.name,
                "error": error,
            }

        updated_outputs = dict(state["step_outputs"])
        updated_outputs[spec.name] = output
        updates: dict[str, Any] = {
            "step_outputs": updated_outputs,
            "next_step_order": order + 1,
            "completed_steps": max(state["completed_steps"], spec.order),
        }

        if spec.name == "review_tests":
            approved = bool(output.get("approved"))
            if not approved:
                fix_items = _stringify_fix_list(output.get("fix_list", []))
                if state["review_loops"] >= max_review_loops:
                    reason = output.get("summary") or "; ".join(fix_items) or "review rejected"
                    updates["failed_step"] = "review_tests"
                    updates["error"] = (
                        f"Step 'review_tests' rejected generated tests after "
                        f"{max_review_loops} fix loop(s): {reason}"
                    )
                else:
                    updates["review_loops"] = state["review_loops"] + 1
                    updates["fix_list"] = fix_items
            else:
                updates["fix_list"] = []
                if approval_callback is not None:
                    merged_state: WorkflowState = {**state, **updates}  # type: ignore[typeddict-item]
                    if not approval_callback(merged_state):
                        updates["failed_step"] = "review_tests"
                        updates["error"] = (
                            "Step 'review_tests' paused: human reviewer rejected test approval."
                        )

        return updates

    return _node


def _make_skipped_node(runner: StepRunner) -> Callable[[WorkflowState], dict[str, Any]]:
    def _node(state: WorkflowState) -> dict[str, Any]:
        failed_step = state["failed_step"] or "previous_step"
        reason = f"Skipped because step '{failed_step}' failed."
        order = state["next_step_order"]
        for idx, name in enumerate(PIPELINE_STEPS, start=1):
            if idx > state["completed_steps"]:
                runner.record_skipped(
                    run_id=state["run_id"],
                    step_order=order,
                    step_name=name,
                    reason=reason,
                )
                order += 1
        return {"next_step_order": order}

    return _node


def _route_after_write(terminal_target: str) -> Callable[[WorkflowState], str]:
    def _router(state: WorkflowState) -> str:
        if state["failed_step"]:
            return "record_skipped"
        if state.get("stop_after") == "write_tests":
            return terminal_target
        return "review_tests"

    return _router


def _route_after_review(
    max_review_loops: int,
    terminal_target: str,
) -> Callable[[WorkflowState], str]:
    def _router(state: WorkflowState) -> str:
        if state["failed_step"]:
            return "record_skipped"
        reviewer = state["step_outputs"].get("review_tests") or {}
        if not reviewer.get("approved") and state["review_loops"] <= max_review_loops:
            return "write_tests"
        if state.get("stop_after") == "review_tests":
            return terminal_target
        return "run_jenkins"

    return _router


def _route_or_halt(next_target: str) -> Callable[[WorkflowState], str]:
    def _router(state: WorkflowState) -> str:
        return "record_skipped" if state["failed_step"] else next_target

    return _router


def _stringify_fix_list(raw_fixes: list[Any]) -> list[str]:
    result: list[str] = []
    for item in raw_fixes:
        if isinstance(item, str):
            result.append(item)
        elif isinstance(item, dict):
            path = item.get("file_path", "")
            issue = item.get("issue", "")
            fix = item.get("suggested_fix", "")
            result.append(f"{path}: {issue} (fix: {fix})".strip(": "))
        else:
            result.append(str(item))
    return result
