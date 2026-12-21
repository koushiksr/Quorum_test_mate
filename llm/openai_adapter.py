"""OpenAI and OpenAI-compatible (internal / vLLM / Ollama) adapter."""

from __future__ import annotations

import json
from typing import Any
from uuid import uuid4

import httpx

from llm.base import (
    LLMError,
    LLMRequest,
    LLMResponse,
    LLMToolTurn,
    ToolCallRequest,
    compute_token_cost,
)

_DEFAULT_BASE_URL = "https://api.openai.com/v1"


class OpenAIAdapter:
    """Calls any OpenAI-compatible /chat/completions endpoint over httpx."""

    def __init__(
        self,
        *,
        model: str,
        api_key: str,
        base_url: str | None = None,
        timeout_seconds: float = 60.0,
        input_cost_per_1m: float = 0.0,
        output_cost_per_1m: float = 0.0,
        http_client: httpx.Client | None = None,
    ) -> None:
        self.model = model
        self._api_key = api_key
        self.base_url = (base_url or _DEFAULT_BASE_URL).rstrip("/")
        self.timeout_seconds = timeout_seconds
        self.input_cost_per_1m = input_cost_per_1m
        self.output_cost_per_1m = output_cost_per_1m
        self._http_client = http_client

    def _headers(self) -> dict[str, str]:
        headers: dict[str, str] = {"Content-Type": "application/json"}
        if self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"
        return headers

    def generate(self, request: LLMRequest) -> LLMResponse:
        """Send a chat completion request and return text with usage metadata."""
        payload: dict[str, Any] = {
            "model": self.model,
            "temperature": request.temperature,
            "messages": [
                {"role": "system", "content": request.system_prompt},
                {"role": "user", "content": request.user_prompt},
            ],
        }
        if request.response_schema is not None:
            payload["response_format"] = {
                "type": "json_schema",
                "json_schema": {
                    "name": "structured_output",
                    "schema": request.response_schema,
                    "strict": True,
                },
            }

        data = _post_json(
            url=f"{self.base_url}/chat/completions",
            headers=self._headers(),
            payload=payload,
            timeout_seconds=self.timeout_seconds,
            provider="openai",
            model=self.model,
            http_client=self._http_client,
        )
        try:
            content = data["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError) as exc:
            raise LLMError(
                f"openai/{self.model} returned unexpected payload shape: {exc}"
            ) from exc
        if not isinstance(content, str):
            raise LLMError(f"openai/{self.model} returned non-text content.")

        usage = data.get("usage") or {}
        in_tok = int(usage.get("prompt_tokens") or 0)
        out_tok = int(usage.get("completion_tokens") or 0)
        return LLMResponse(
            content=content,
            model_used=str(data.get("model") or self.model),
            input_tokens=in_tok,
            output_tokens=out_tok,
            token_cost=compute_token_cost(
                input_tokens=in_tok,
                output_tokens=out_tok,
                input_cost_per_1m=self.input_cost_per_1m,
                output_cost_per_1m=self.output_cost_per_1m,
            ),
        )

    def generate_with_tools(
        self,
        *,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        temperature: float = 0.0,
    ) -> LLMToolTurn:
        """Send one OpenAI-format tool-calling chat turn for ReAct agents."""
        payload: dict[str, Any] = {
            "model": self.model,
            "temperature": temperature,
            "messages": messages,
        }
        if tools:
            payload["tools"] = tools

        data = _post_json(
            url=f"{self.base_url}/chat/completions",
            headers=self._headers(),
            payload=payload,
            timeout_seconds=self.timeout_seconds,
            provider="openai",
            model=self.model,
            http_client=self._http_client,
        )
        try:
            message = data["choices"][0]["message"]
        except (KeyError, IndexError, TypeError) as exc:
            raise LLMError(f"openai/{self.model} returned unexpected tool payload: {exc}") from exc

        parsed_calls: list[ToolCallRequest] = []
        for raw_call in message.get("tool_calls") or []:
            fn = raw_call.get("function") or {}
            raw_args = fn.get("arguments") or "{}"
            try:
                args = json.loads(raw_args) if isinstance(raw_args, str) else dict(raw_args)
            except (ValueError, TypeError):
                args = {}
            parsed_calls.append(
                ToolCallRequest(
                    id=str(raw_call.get("id") or f"call_{uuid4().hex[:8]}"),
                    name=str(fn.get("name") or ""),
                    args=args if isinstance(args, dict) else {},
                )
            )

        usage = data.get("usage") or {}
        in_tok = int(usage.get("prompt_tokens") or 0)
        out_tok = int(usage.get("completion_tokens") or 0)
        return LLMToolTurn(
            content=str(message.get("content") or ""),
            tool_calls=parsed_calls,
            model_used=str(data.get("model") or self.model),
            input_tokens=in_tok,
            output_tokens=out_tok,
            token_cost=compute_token_cost(
                input_tokens=in_tok,
                output_tokens=out_tok,
                input_cost_per_1m=self.input_cost_per_1m,
                output_cost_per_1m=self.output_cost_per_1m,
            ),
        )


def _post_json(
    *,
    url: str,
    headers: dict[str, str],
    payload: dict[str, Any],
    timeout_seconds: float,
    provider: str,
    model: str,
    http_client: httpx.Client | None,
) -> dict[str, Any]:
    try:
        if http_client is not None:
            response = http_client.post(url, headers=headers, json=payload, timeout=timeout_seconds)
        else:
            with httpx.Client(timeout=timeout_seconds) as client:
                response = client.post(url, headers=headers, json=payload)
        response.raise_for_status()
        parsed = response.json()
    except httpx.HTTPStatusError as exc:
        body = exc.response.text[:300]
        raise LLMError(
            f"{provider}/{model} HTTP {exc.response.status_code}: {body}"
        ) from exc
    except httpx.HTTPError as exc:
        raise LLMError(f"{provider}/{model} request failed: {exc}") from exc
    except ValueError as exc:
        raise LLMError(f"{provider}/{model} returned invalid JSON: {exc}") from exc

    if not isinstance(parsed, dict):
        raise LLMError(f"{provider}/{model} returned non-object JSON payload.")
    return parsed
