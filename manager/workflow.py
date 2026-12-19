"""Plain-code LangGraph orchestrator moving runs through fixed ordered steps."""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, TypedDict

from langgraph.graph import END, START, StateGraph
from langsmith import traceable, tracing_context
from pydantic import BaseModel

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


class WorkflowState(TypedDict):
    """Mutable state carried across fixed LangGraph nodes."""

    run_id: str
    request: dict[str, Any]
    fault: dict[str, Any] | None
    step_outputs: dict[str, dict[str, Any]]
    completed_steps: int
    failed_step: str | None
    error: str | None


@dataclass(frozen=True)
class StepDefinition:
    """Declarative binding of one ordered workflow step and its typed contracts."""

    order: int
    name: str
    input_model: type[BaseModel]
    output_model: type[BaseModel]
    handler: Callable[[Any, FaultInjection | None], dict[str, Any]]
    build_input: Callable[[WorkflowState], dict[str, Any]]


def _build_write_tests_input(state: WorkflowState) -> dict[str, Any]:
    req = state["request"]
    return {
        "run_id": state["run_id"],
        "repo_ref": req["repo_ref"],
        "diff_text": req["diff_text"],
        "notes_paths": req["notes_paths"],
    }


def _build_review_tests_input(state: WorkflowState) -> dict[str, Any]:
    prev = state["step_outputs"]["write_tests"]
    return {
        "run_id": state["run_id"],
        "generated_files": prev["generated_files"],
        "plan_summary": prev["plan_summary"],
        "handoff": prev["handoff"],
    }


def _build_run_jenkins_input(state: WorkflowState) -> dict[str, Any]:
    writer = state["step_outputs"]["write_tests"]
    reviewer = state["step_outputs"]["review_tests"]
    return {
        "run_id": state["run_id"],
        "approved": reviewer["approved"],
        "test_files": writer["generated_files"],
        "handoff": reviewer["handoff"],
    }


def _build_analyze_failures_input(state: WorkflowState) -> dict[str, Any]:
    jenkins = state["step_outputs"]["run_jenkins"]
    return {
        "run_id": state["run_id"],
        "build_number": jenkins["build_number"],
        "environment_ok": jenkins["environment_ok"],
        "failed_tests": jenkins["failed_tests"],
        "log_excerpt": jenkins["log_excerpt"],
        "handoff": jenkins["handoff"],
    }


def _build_write_report_input(state: WorkflowState) -> dict[str, Any]:
    jenkins = state["step_outputs"]["run_jenkins"]
    analyst = state["step_outputs"]["analyze_failures"]
    return {
        "run_id": state["run_id"],
        "build_number": jenkins["build_number"],
        "failure_groups": analyst["failure_groups"],
        "flaky_tests": analyst["flaky_tests"],
        "handoff": analyst["handoff"],
    }


STEP_DEFINITIONS: tuple[StepDefinition, ...] = (
    StepDefinition(
        order=1,
        name="write_tests",
        input_model=TestWriterInput,
        output_model=TestWriterOutput,
        handler=placeholder_write_tests,
        build_input=_build_write_tests_input,
    ),
    StepDefinition(
        order=2,
        name="review_tests",
        input_model=TestReviewerInput,
        output_model=TestReviewerOutput,
        handler=placeholder_review_tests,
        build_input=_build_review_tests_input,
    ),
    StepDefinition(
        order=3,
        name="run_jenkins",
        input_model=JenkinsRunInput,
        output_model=JenkinsRunOutput,
        handler=placeholder_run_jenkins,
        build_input=_build_run_jenkins_input,
    ),
    StepDefinition(
        order=4,
        name="analyze_failures",
        input_model=FailureAnalystInput,
        output_model=FailureAnalystOutput,
        handler=placeholder_analyze_failures,
        build_input=_build_analyze_failures_input,
    ),
    StepDefinition(
        order=5,
        name="write_report",
        input_model=ReportWriterInput,
        output_model=ReportWriterOutput,
        handler=placeholder_write_report,
        build_input=_build_write_report_input,
    ),
)

PIPELINE_STEPS: tuple[str, ...] = tuple(defn.name for defn in STEP_DEFINITIONS)


def build_workflow_graph(
    runner: StepRunner,
    *,
    init_node: Callable[[WorkflowState], dict[str, Any]] | None = None,
    finalize_node: Callable[[WorkflowState], dict[str, Any]] | None = None,
    input_schema: type[Any] | None = None,
) -> Any:
    """Compile the fixed-order LangGraph workflow with fail-fast schema routing."""
    graph = StateGraph(WorkflowState, input_schema=input_schema)

    if init_node is not None:
        graph.add_node("init_run", init_node)
        graph.add_edge(START, "init_run")
        graph.add_edge("init_run", STEP_DEFINITIONS[0].name)
    else:
        graph.add_edge(START, STEP_DEFINITIONS[0].name)

    for defn in STEP_DEFINITIONS:
        graph.add_node(defn.name, _make_step_node(defn, runner))

    graph.add_node("record_skipped", _make_skipped_node(runner))

    terminal_target = "finalize_run" if finalize_node is not None else END
    if finalize_node is not None:
        graph.add_node("finalize_run", finalize_node)
        graph.add_edge("finalize_run", END)

    for idx, defn in enumerate(STEP_DEFINITIONS):
        next_target = (
            STEP_DEFINITIONS[idx + 1].name
            if idx + 1 < len(STEP_DEFINITIONS)
            else terminal_target
        )
        graph.add_conditional_edges(
            defn.name,
            _route_or_halt(next_target),
            {next_target: next_target, "record_skipped": "record_skipped"},
        )

    graph.add_edge("record_skipped", terminal_target)
    return graph.compile()


def get_workflow_mermaid() -> str:
    """Return the Mermaid diagram string for the fixed-order LangGraph workflow."""
    compiled = build_workflow_graph(StepRunner(SqliteRunLogStore(":memory:")))
    return compiled.get_graph().draw_mermaid()


def run_workflow(
    request: RunRequest,
    *,
    store: RunLogStore | None = None,
    fault: FaultInjection | None = None,
    retry_policy: RetryPolicy | None = None,
    on_step: Callable[[StepRecord], None] | None = None,
) -> PipelineResult:
    """Create a run ID, execute the LangGraph workflow, and save full run logs."""
    if fault is not None and fault.step_name not in PIPELINE_STEPS:
        valid = ", ".join(PIPELINE_STEPS)
        raise ValueError(f"Unknown fault step '{fault.step_name}'. Expected one of: {valid}")

    run_store = store or SqliteRunLogStore()
    run_id = generate_run_id()
    started_at = datetime.now(UTC)
    t0 = time.perf_counter()

    run_store.create_run(
        RunRecord(
            run_id=run_id,
            status=RunStatus.RUNNING,
            trigger=request.trigger,
            repo_ref=request.repo_ref,
            started_at=started_at,
        )
    )

    runner = StepRunner(run_store, retry_policy=retry_policy, on_step=on_step)
    compiled = build_workflow_graph(runner)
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
        "step_outputs": {},
        "completed_steps": 0,
        "failed_step": None,
        "error": None,
    }

    @traceable(name="testmate.workflow", run_type="chain")
    def _invoke_graph(state: WorkflowState) -> WorkflowState:
        return compiled.invoke(state, config=run_config)

    with tracing_context(
        project_name=trace_cfg.project,
        tags=run_config["tags"],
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

    report_out = final_state["step_outputs"].get("write_report")
    return PipelineResult(
        run_id=run_id,
        status=status,
        failed_step=failed_step,
        error=error,
        report_path=report_out.get("report_path") if report_out else None,
        duration_ms=total_ms,
    )


def _make_step_node(
    defn: StepDefinition,
    runner: StepRunner,
) -> Callable[[WorkflowState], dict[str, Any]]:
    def _node(state: WorkflowState) -> dict[str, Any]:
        fault = FaultInjection.model_validate(state["fault"]) if state["fault"] else None
        raw_input = defn.build_input(state)
        if fault is not None and fault.step_name == defn.name and fault.mode == "handoff":
            raw_input = {"invalid_handoff_payload": True}

        def _call(validated_in: BaseModel) -> dict[str, Any]:
            result = defn.handler(validated_in, fault)
            return inject_bad_output(defn.name, fault, result)

        output, error = runner.execute(
            run_id=state["run_id"],
            step_order=defn.order,
            step_name=defn.name,
            input_model=defn.input_model,
            output_model=defn.output_model,
            raw_input=raw_input,
            fn=_call,
            model_used=None,
        )
        if error is not None or output is None:
            return {
                "completed_steps": defn.order,
                "failed_step": defn.name,
                "error": error,
            }

        updated_outputs = dict(state["step_outputs"])
        updated_outputs[defn.name] = output
        return {
            "step_outputs": updated_outputs,
            "completed_steps": defn.order,
        }

    return _node


def _make_skipped_node(runner: StepRunner) -> Callable[[WorkflowState], dict[str, Any]]:
    def _node(state: WorkflowState) -> dict[str, Any]:
        failed_step = state["failed_step"] or "previous_step"
        reason = f"Skipped because step '{failed_step}' failed."
        for defn in STEP_DEFINITIONS:
            if defn.order > state["completed_steps"]:
                runner.record_skipped(
                    run_id=state["run_id"],
                    step_order=defn.order,
                    step_name=defn.name,
                    reason=reason,
                )
        return {}

    return _node


def _route_or_halt(next_target: str) -> Callable[[WorkflowState], str]:
    def _router(state: WorkflowState) -> str:
        return "record_skipped" if state["failed_step"] else next_target

    return _router
