"""Google Gemini REST API adapter with single-shot and tool-calling support."""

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

_DEFAULT_BASE_URL = "https://generativelanguage.googleapis.com"


class GeminiAdapter:
    """Calls Gemini generateContent over httpx using the x-goog-api-key header."""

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
        return {"Content-Type": "application/json", "x-goog-api-key": self._api_key}

    def generate(self, request: LLMRequest) -> LLMResponse:
        """Send a generateContent request and return text with usage metadata."""
        generation_config: dict[str, Any] = {"temperature": request.temperature}
        if request.response_schema is not None:
            generation_config["responseMimeType"] = "application/json"

        payload: dict[str, Any] = {
            "system_instruction": {"parts": [{"text": request.system_prompt}]},
            "contents": [{"role": "user", "parts": [{"text": request.user_prompt}]}],
            "generationConfig": generation_config,
        }
        data = _post_json(
            url=f"{self.base_url}/v1beta/models/{self.model}:generateContent",
            headers=self._headers(),
            payload=payload,
            timeout_seconds=self.timeout_seconds,
            provider="gemini",
            model=self.model,
            http_client=self._http_client,
        )
        try:
            parts = data["candidates"][0]["content"]["parts"]
            text = "".join(
                part["text"] for part in parts if isinstance(part, dict) and "text" in part
            )
        except (KeyError, IndexError, TypeError) as exc:
            raise LLMError(
                f"gemini/{self.model} returned unexpected payload shape: {exc}"
            ) from exc
        if not text:
            raise LLMError(f"gemini/{self.model} returned empty content.")

        usage = data.get("usageMetadata") or {}
        in_tok = int(usage.get("promptTokenCount") or 0)
        out_tok = int(usage.get("candidatesTokenCount") or 0)
        return LLMResponse(
            content=text,
            model_used=self.model,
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
        """Convert OpenAI-style messages/tools to Gemini functionCalling format."""
        system_parts: list[str] = []
        contents: list[dict[str, Any]] = []
        for msg in messages:
            role = msg.get("role")
            if role == "system":
                system_parts.append(str(msg.get("content") or ""))
            elif role == "assistant" and msg.get("tool_calls"):
                parts: list[dict[str, Any]] = []
                if msg.get("content"):
                    parts.append({"text": str(msg["content"])})
                for call in msg["tool_calls"]:
                    fn = call.get("function") or {}
                    raw_args = fn.get("arguments") or "{}"
                    args = json.loads(raw_args) if isinstance(raw_args, str) else dict(raw_args)
                    parts.append({"functionCall": {"name": fn.get("name", ""), "args": args}})
                contents.append({"role": "model", "parts": parts})
            elif role == "tool":
                contents.append(
                    {
                        "role": "user",
                        "parts": [
                            {
                                "functionResponse": {
                                    "name": str(msg.get("name") or "tool"),
                                    "response": {"result": str(msg.get("content") or "")},
                                }
                            }
                        ],
                    }
                )
            else:
                g_role = "model" if role == "assistant" else "user"
                contents.append(
                    {"role": g_role, "parts": [{"text": str(msg.get("content") or "")}]}
                )

        payload: dict[str, Any] = {
            "contents": contents,
            "generationConfig": {"temperature": temperature},
        }
        if system_parts:
            payload["system_instruction"] = {"parts": [{"text": "\n\n".join(system_parts)}]}
        if tools:
            payload["tools"] = [
                {
                    "functionDeclarations": [
                        {
                            "name": t["function"]["name"],
                            "description": t["function"].get("description", ""),
                            "parameters": t["function"].get("parameters", {"type": "object"}),
                        }
                        for t in tools
                    ]
                }
            ]

        data = _post_json(
            url=f"{self.base_url}/v1beta/models/{self.model}:generateContent",
            headers=self._headers(),
            payload=payload,
            timeout_seconds=self.timeout_seconds,
            provider="gemini",
            model=self.model,
            http_client=self._http_client,
        )
        texts: list[str] = []
        calls: list[ToolCallRequest] = []
        for part in (data.get("candidates") or [{}])[0].get("content", {}).get("parts") or []:
            if "text" in part:
                texts.append(str(part["text"]))
            elif "functionCall" in part:
                fc = part["functionCall"]
                calls.append(
                    ToolCallRequest(
                        id=f"call_{uuid4().hex[:8]}",
                        name=str(fc.get("name") or ""),
                        args=dict(fc.get("args") or {}),
                    )
                )
        usage = data.get("usageMetadata") or {}
        in_tok = int(usage.get("promptTokenCount") or 0)
        out_tok = int(usage.get("candidatesTokenCount") or 0)
        return LLMToolTurn(
            content="".join(texts),
            tool_calls=calls,
            model_used=self.model,
            input_tokens=in_tok,
            output_tokens=out_tok,
            token_cost=compute_token_cost(
                input_tokens=in_tok,
                output_tokens=out_tok,
                input_cost_per_1m=self.input_cost_per_1m,
                output_cost_per_1m=self.output_cost_per_1m,
            ),
        )
