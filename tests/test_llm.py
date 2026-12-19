"""Tests for the single LLM interface, env config, and all three provider adapters."""

from __future__ import annotations

import json

import httpx
import pytest

from llm.anthropic_adapter import AnthropicAdapter
from llm.base import LLMError, LLMRequest
from llm.config import create_llm_client, get_llm_config
from llm.gemini_adapter import GeminiAdapter
from llm.openai_adapter import OpenAIAdapter


def test_llm_config_tier_selection_and_secret_hygiene(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LLM_PROVIDER", "openai")
    monkeypatch.setenv("LLM_STRONG_MODEL", "strong-m")
    monkeypatch.setenv("LLM_CHEAP_MODEL", "cheap-m")
    monkeypatch.setenv("LLM_API_KEY", "sk-secret-value")
    monkeypatch.delenv("LLM_BASE_URL", raising=False)

    strong = get_llm_config("strong", load_env=False)
    cheap = get_llm_config("cheap", load_env=False)
    assert strong.model == "strong-m"
    assert cheap.model == "cheap-m"
    assert strong.has_api_key is True
    assert "sk-secret-value" not in strong.model_dump_json()


def test_llm_config_errors_and_internal_unauth_openai_endpoint(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("LLM_PROVIDER", "bad-provider")
    with pytest.raises(LLMError, match="Unsupported LLM_PROVIDER"):
        get_llm_config("strong", load_env=False)

    monkeypatch.setenv("LLM_PROVIDER", "openai")
    monkeypatch.delenv("LLM_STRONG_MODEL", raising=False)
    with pytest.raises(LLMError, match="LLM_STRONG_MODEL is not set"):
        get_llm_config("strong", load_env=False)

    monkeypatch.setenv("LLM_STRONG_MODEL", "local-qwen")
    monkeypatch.delenv("LLM_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setenv("LLM_BASE_URL", "http://localhost:11434/v1")
    client = create_llm_client("strong", load_env=False)
    assert isinstance(client, OpenAIAdapter)


def test_openai_adapter_parses_content_usage_and_cost() -> None:
    seen: dict[str, object] = {}

    def handler(req: httpx.Request) -> httpx.Response:
        seen["url"] = str(req.url)
        seen["auth"] = req.headers.get("authorization")
        seen["body"] = json.loads(req.content)
        return httpx.Response(
            200,
            json={
                "model": "gpt-4.1",
                "choices": [{"message": {"content": '{"ok": true}'}}],
                "usage": {"prompt_tokens": 1000, "completion_tokens": 500},
            },
        )

    adapter = OpenAIAdapter(
        model="gpt-4.1",
        api_key="test-key",
        input_cost_per_1m=2.0,
        output_cost_per_1m=8.0,
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    resp = adapter.generate(
        LLMRequest(system_prompt="sys", user_prompt="usr", response_schema={"type": "object"})
    )

    assert seen["url"] == "https://api.openai.com/v1/chat/completions"
    assert seen["auth"] == "Bearer test-key"
    assert seen["body"]["response_format"]["type"] == "json_schema"  # type: ignore[index]
    assert resp.content == '{"ok": true}'
    assert resp.input_tokens == 1000
    assert resp.output_tokens == 500
    assert resp.token_cost == pytest.approx(0.006)


def test_anthropic_and_gemini_adapters_and_http_error() -> None:
    def anthropic_handler(req: httpx.Request) -> httpx.Response:
        assert req.headers.get("x-api-key") == "ant-key"
        return httpx.Response(
            200,
            json={
                "model": "claude-test",
                "content": [{"type": "text", "text": '{"ok": true}'}],
                "usage": {"input_tokens": 200, "output_tokens": 100},
            },
        )

    anthropic = AnthropicAdapter(
        model="claude-test",
        api_key="ant-key",
        http_client=httpx.Client(transport=httpx.MockTransport(anthropic_handler)),
    )
    a_resp = anthropic.generate(LLMRequest(system_prompt="sys", user_prompt="usr"))
    assert a_resp.model_used == "claude-test"
    assert a_resp.input_tokens == 200

    def gemini_handler(req: httpx.Request) -> httpx.Response:
        assert "key=" not in str(req.url)
        assert req.headers.get("x-goog-api-key") == "gem-key"
        return httpx.Response(
            200,
            json={
                "candidates": [{"content": {"parts": [{"text": '{"ok": true}'}]}}],
                "usageMetadata": {"promptTokenCount": 300, "candidatesTokenCount": 150},
            },
        )

    gemini = GeminiAdapter(
        model="gemini-test",
        api_key="gem-key",
        http_client=httpx.Client(transport=httpx.MockTransport(gemini_handler)),
    )
    g_resp = gemini.generate(
        LLMRequest(system_prompt="sys", user_prompt="usr", response_schema={"type": "object"})
    )
    assert g_resp.input_tokens == 300
    assert g_resp.output_tokens == 150

    def fail_handler(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(401, text="bad key")

    failing = OpenAIAdapter(
        model="m",
        api_key="secret",
        http_client=httpx.Client(transport=httpx.MockTransport(fail_handler)),
    )
    with pytest.raises(LLMError, match="HTTP 401"):
        failing.generate(LLMRequest(system_prompt="sys", user_prompt="usr"))
