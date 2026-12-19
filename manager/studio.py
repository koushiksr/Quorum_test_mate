"""LangGraph Studio entrypoint exposing the compiled Testmate workflow graph."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, TypedDict

from manager.runner import StepRunner
from manager.workflow import build_workflow_graph
from models.contracts import FaultInjection, RunRequest
from models.runlog import RunRecord, RunStatus
from runlog.store import RunLogStore, SqliteRunLogStore, generate_run_id


class StudioInput(TypedDict, total=False):
    """Minimal input accepted when launching a run interactively from LangSmith Studio."""

    request: dict[str, Any]
    fault: dict[str, Any] | None


def build_studio_graph(store: RunLogStore | None = None) -> Any:
    """Build the flat Testmate graph with automatic SQLite run creation for Studio."""
    run_store = store or SqliteRunLogStore()
    runner = StepRunner(run_store)

    def _init_run(state: dict[str, Any]) -> dict[str, Any]:
        request = RunRequest.model_validate(state.get("request") or {})
        raw_fault = state.get("fault")
        fault = FaultInjection.model_validate(raw_fault) if raw_fault else None
        run_id = state.get("run_id") or generate_run_id()

        if run_store.get_run(run_id) is None:
            run_store.create_run(
                RunRecord(
                    run_id=run_id,
                    status=RunStatus.RUNNING,
                    trigger=request.trigger,
                    repo_ref=request.repo_ref,
                    started_at=datetime.now(UTC),
                )
            )

        return {
            "run_id": run_id,
            "request": request.model_dump(mode="json"),
            "fault": fault.model_dump(mode="json") if fault else None,
            "step_outputs": {},
            "completed_steps": 0,
            "failed_step": None,
            "error": None,
        }

    def _finalize_run(state: dict[str, Any]) -> dict[str, Any]:
        run_id = state["run_id"]
        detail = run_store.get_run(run_id)
        now = datetime.now(UTC)
        duration_ms = 0.0
        if detail is not None:
            duration_ms = max(0.0, (now - detail.run.started_at).total_seconds() * 1000.0)
        status = RunStatus.FAILED if state.get("failed_step") else RunStatus.PASSED
        run_store.finish_run(
            run_id=run_id,
            status=status,
            finished_at=now,
            duration_ms=duration_ms,
            error=state.get("error"),
        )
        return {}

    return build_workflow_graph(
        runner,
        init_node=_init_run,
        finalize_node=_finalize_run,
        input_schema=StudioInput,
    )


graph = build_studio_graph()
