"""Tests for LangSmith tracing configuration and run metadata helpers."""

from __future__ import annotations

import pytest

from manager.tracing import (
    build_langgraph_run_config,
    format_tracing_status,
    get_tracing_config,
)


def test_tracing_config_defaults_disabled_without_key(monkeypatch: pytest.MonkeyPatch) -> None:
    for var in (
        "LANGSMITH_TRACING",
        "LANGCHAIN_TRACING_V2",
        "LANGSMITH_API_KEY",
        "LANGCHAIN_API_KEY",
        "LANGSMITH_PROJECT",
        "LANGCHAIN_PROJECT",
        "LANGSMITH_ENDPOINT",
    ):
        monkeypatch.delenv(var, raising=False)

    cfg = get_tracing_config(load_env=False)
    assert cfg.requested is False
    assert cfg.has_api_key is False
    assert cfg.active is False
    assert cfg.project == "testmate"
    assert "disabled" in format_tracing_status(cfg)


def test_tracing_config_requires_api_key_and_never_leaks_secret(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("LANGSMITH_TRACING", "true")
    monkeypatch.delenv("LANGSMITH_API_KEY", raising=False)
    monkeypatch.delenv("LANGCHAIN_API_KEY", raising=False)
    monkeypatch.delenv("LANGSMITH_WORKSPACE_ID", raising=False)
    monkeypatch.delenv("LANGCHAIN_WORKSPACE_ID", raising=False)
    monkeypatch.delenv("LANGSMITH_ENDPOINT", raising=False)

    missing_key_cfg = get_tracing_config(load_env=False)
    assert missing_key_cfg.requested is True
    assert missing_key_cfg.active is False
    assert "LANGSMITH_API_KEY missing" in format_tracing_status(missing_key_cfg)

    monkeypatch.setenv("LANGSMITH_API_KEY", "lsv2_secret_value")
    monkeypatch.setenv("LANGSMITH_PROJECT", "testmate-prod")
    monkeypatch.setenv("LANGSMITH_WORKSPACE_ID", "test-learn")
    bad_ws_cfg = get_tracing_config(load_env=False)
    assert bad_ws_cfg.workspace_id_valid is False
    assert bad_ws_cfg.active is False
    assert "must be a UUID" in format_tracing_status(bad_ws_cfg)

    monkeypatch.setenv("LANGSMITH_WORKSPACE_ID", "12345678-1234-5678-1234-567812345678")
    active_cfg = get_tracing_config(load_env=False)
    assert active_cfg.active is True
    assert active_cfg.workspace_id_valid is True
    assert active_cfg.project == "testmate-prod"
    assert "lsv2_secret_value" not in active_cfg.model_dump_json()
    assert format_tracing_status(active_cfg) == (
        "LangSmith active (project=testmate-prod, endpoint=https://api.smith.langchain.com)"
    )


def test_build_langgraph_run_config_attaches_run_id_metadata() -> None:
    cfg = build_langgraph_run_config("run-123", repo_ref="main", trigger="manual")
    assert cfg["run_name"] == "testmate:run-123"
    assert cfg["metadata"] == {"run_id": "run-123", "repo_ref": "main", "trigger": "manual"}
    assert "testmate" in cfg["tags"]
