"""LangSmith tracing configuration and LangGraph run metadata helpers."""

from __future__ import annotations

import logging
import os
from typing import Any
from uuid import UUID

from dotenv import load_dotenv
from pydantic import BaseModel, ConfigDict

logger = logging.getLogger("testmate.tracing")

_DEFAULT_ENDPOINT = "https://api.smith.langchain.com"


class TracingConfig(BaseModel):
    """Sanitized LangSmith tracing status (never stores raw API keys)."""

    model_config = ConfigDict(extra="forbid")

    requested: bool
    has_api_key: bool
    project: str
    endpoint: str
    workspace_id_valid: bool = True
    active: bool


def get_tracing_config(*, load_env: bool = True) -> TracingConfig:
    """Read LangSmith tracing settings from environment variables without exposing secrets."""
    if load_env:
        load_dotenv()

    raw_flag = (
        os.getenv("LANGSMITH_TRACING")
        or os.getenv("LANGCHAIN_TRACING_V2")
        or "false"
    ).strip().lower()
    requested = raw_flag in {"1", "true", "yes", "on"}

    api_key = (
        os.getenv("LANGSMITH_API_KEY")
        or os.getenv("LANGCHAIN_API_KEY")
        or ""
    ).strip()
    has_api_key = bool(api_key)

    project = (
        os.getenv("LANGSMITH_PROJECT")
        or os.getenv("LANGCHAIN_PROJECT")
        or "testmate"
    ).strip() or "testmate"
    endpoint = (os.getenv("LANGSMITH_ENDPOINT") or _DEFAULT_ENDPOINT).strip() or _DEFAULT_ENDPOINT

    workspace_id = (
        os.getenv("LANGSMITH_WORKSPACE_ID")
        or os.getenv("LANGCHAIN_WORKSPACE_ID")
        or ""
    ).strip()
    workspace_id_valid = _is_valid_workspace_id(workspace_id)

    active = requested and has_api_key and workspace_id_valid
    if requested and not has_api_key:
        logger.warning(
            "LANGSMITH_TRACING is enabled, but LANGSMITH_API_KEY is unset; "
            "skipping remote LangSmith tracing."
        )
    elif requested and not workspace_id_valid:
        logger.warning(
            "LANGSMITH_WORKSPACE_ID=%r is not a valid UUID (use the Workspace ID from "
            "LangSmith Settings -> General, not the workspace name); skipping remote tracing.",
            workspace_id,
        )

    return TracingConfig(
        requested=requested,
        has_api_key=has_api_key,
        project=project,
        endpoint=endpoint,
        workspace_id_valid=workspace_id_valid,
        active=active,
    )


def build_langgraph_run_config(
    run_id: str,
    *,
    repo_ref: str,
    trigger: str,
) -> dict[str, Any]:
    """Build LangGraph RunnableConfig carrying run_id, tags, and metadata for LangSmith."""
    return {
        "run_name": f"testmate:{run_id}",
        "tags": ["testmate", f"trigger:{trigger}"],
        "metadata": {
            "run_id": run_id,
            "repo_ref": repo_ref,
            "trigger": trigger,
        },
    }


def format_tracing_status(config: TracingConfig) -> str:
    """Render a short human-readable summary of LangSmith tracing status."""
    if config.active:
        return f"LangSmith active (project={config.project}, endpoint={config.endpoint})"
    if config.requested and not config.has_api_key:
        return "LangSmith disabled (LANGSMITH_API_KEY missing; local SQLite only)"
    if config.requested and not config.workspace_id_valid:
        return (
            "LangSmith disabled (LANGSMITH_WORKSPACE_ID must be a UUID, not a name; "
            "local SQLite only)"
        )
    return "disabled (local SQLite only)"


def _is_valid_workspace_id(value: str) -> bool:
    if not value:
        return True
    try:
        UUID(value)
    except ValueError:
        return False
    return True
