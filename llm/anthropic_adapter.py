"""Anthropic Messages API adapter with single-shot and tool-calling support."""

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
from llm.openai_adapter import _post_json

_DEFAULT_BASE_URL = "https://api.anthropic.com"
_ANTHROPIC_VERSION = "2023-06-01"


class AnthropicAdapter:
    """Calls Anthropic's /v1/messages endpoint over httpx."""

    def __init__(
        self,
        *,
        model: str,
        api_key: str,
        base_url: str | None = None,
        timeout_seconds: float = 60.0,
        max_tokens: int = 4096,
        input_cost_per_1m: float = 0.0,
        output_cost_per_1m: float = 0.0,
        http_client: httpx.Client | None = None,
    ) -> None:
        self.model = model
        self._api_key = api_key
        self.base_url = (base_url or _DEFAULT_BASE_URL).rstrip("/")
        self.timeout_seconds = timeout_seconds
        self.max_tokens = max_tokens
        self.input_cost_per_1m = input_cost_per_1m
        self.output_cost_per_1m = output_cost_per_1m
        self._http_client = http_client

    def _headers(self) -> dict[str, str]:
        return {
            "Content-Type": "application/json",
            "x-api-key": self._api_key,
            "anthropic-version": _ANTHROPIC_VERSION,
        }

    def generate(self, request: LLMRequest) -> LLMResponse:
        """Send a Messages request and return text with usage metadata."""
        payload: dict[str, Any] = {
            "model": self.model,
            "max_tokens": self.max_tokens,
            "temperature": request.temperature,
            "system": request.system_prompt,
            "messages": [{"role": "user", "content": request.user_prompt}],
        }
        data = _post_json(
            url=f"{self.base_url}/v1/messages",
            headers=self._headers(),
            payload=payload,
            timeout_seconds=self.timeout_seconds,
            provider="anthropic",
            model=self.model,
            http_client=self._http_client,
        )
        try:
            blocks = data["content"]
            text = "".join(
                block["text"] for block in blocks if isinstance(block, dict) and "text" in block
            )
        except (KeyError, TypeError) as exc:
            raise LLMError(
                f"anthropic/{self.model} returned unexpected payload shape: {exc}"
            ) from exc
        if not text:
            raise LLMError(f"anthropic/{self.model} returned empty content.")

        usage = data.get("usage") or {}
        in_tok = int(usage.get("input_tokens") or 0)
        out_tok = int(usage.get("output_tokens") or 0)
        return LLMResponse(
            content=text,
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
        """Convert OpenAI-style messages/tools to Anthropic Messages tool_use format."""
        system_parts: list[str] = []
        converted: list[dict[str, Any]] = []
        for msg in messages:
            role = msg.get("role")
            if role == "system":
                system_parts.append(str(msg.get("content") or ""))
            elif role == "assistant" and msg.get("tool_calls"):
                blocks: list[dict[str, Any]] = []
                if msg.get("content"):
                    blocks.append({"type": "text", "text": str(msg["content"])})
                for call in msg["tool_calls"]:
                    fn = call.get("function") or {}
                    raw_args = fn.get("arguments") or "{}"
                    args = json.loads(raw_args) if isinstance(raw_args, str) else dict(raw_args)
                    blocks.append(
                        {
                            "type": "tool_use",
                            "id": call.get("id") or f"call_{uuid4().hex[:8]}",
                            "name": fn.get("name", ""),
                            "input": args,
                        }
                    )
                converted.append({"role": "assistant", "content": blocks})
            elif role == "tool":
                converted.append(
                    {
                        "role": "user",
                        "content": [
                            {
                                "type": "tool_result",
                                "tool_use_id": msg.get("tool_call_id", ""),
                                "content": str(msg.get("content") or ""),
                            }
                        ],
                    }
                )
            else:
                converted.append({"role": role or "user", "content": str(msg.get("content") or "")})

        ant_tools = [
            {
                "name": t["function"]["name"],
                "description": t["function"].get("description", ""),
                "input_schema": t["function"].get("parameters", {"type": "object"}),
            }
            for t in tools
        ]
        payload: dict[str, Any] = {
            "model": self.model,
            "max_tokens": self.max_tokens,
            "temperature": temperature,
            "system": "\n\n".join(system_parts),
            "messages": converted,
        }
        if ant_tools:
            payload["tools"] = ant_tools

        data = _post_json(
            url=f"{self.base_url}/v1/messages",
            headers=self._headers(),
            payload=payload,
            timeout_seconds=self.timeout_seconds,
            provider="anthropic",
            model=self.model,
            http_client=self._http_client,
        )
        texts: list[str] = []
        calls: list[ToolCallRequest] = []
        for block in data.get("content") or []:
            if block.get("type") == "text":
                texts.append(str(block.get("text") or ""))
            elif block.get("type") == "tool_use":
                calls.append(
                    ToolCallRequest(
                        id=str(block.get("id") or f"call_{uuid4().hex[:8]}"),
                        name=str(block.get("name") or ""),
                        args=dict(block.get("input") or {}),
                    )
                )
        usage = data.get("usage") or {}
        in_tok = int(usage.get("input_tokens") or 0)
        out_tok = int(usage.get("output_tokens") or 0)
        return LLMToolTurn(
            content="".join(texts),
            tool_calls=calls,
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
