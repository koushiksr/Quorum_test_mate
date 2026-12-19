"""Shared pytest fixtures keeping tests isolated from local .env secrets and tracing."""

from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def _isolate_env_tracing(monkeypatch: pytest.MonkeyPatch) -> None:
    """Prevent pytest runs from sending traces to a developer's LangSmith project."""
    monkeypatch.setenv("LANGSMITH_TRACING", "false")
    monkeypatch.setenv("LANGCHAIN_TRACING_V2", "false")
    monkeypatch.delenv("LANGSMITH_API_KEY", raising=False)
    monkeypatch.delenv("LANGCHAIN_API_KEY", raising=False)
    monkeypatch.delenv("LANGSMITH_WORKSPACE_ID", raising=False)
    monkeypatch.delenv("LANGCHAIN_WORKSPACE_ID", raising=False)
    monkeypatch.delenv("LANGSMITH_ENDPOINT", raising=False)
    monkeypatch.delenv("LANGCHAIN_ENDPOINT", raising=False)
