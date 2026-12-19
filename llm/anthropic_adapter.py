"""Anthropic Messages API adapter."""

from __future__ import annotations

from typing import Any

import httpx

from llm.base import LLMError, LLMRequest, LLMResponse, compute_token_cost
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

    def generate(self, request: LLMRequest) -> LLMResponse:
        """Send a Messages request and return text with usage metadata."""
        url = f"{self.base_url}/v1/messages"
        headers = {
            "Content-Type": "application/json",
            "x-api-key": self._api_key,
            "anthropic-version": _ANTHROPIC_VERSION,
        }
        payload: dict[str, Any] = {
            "model": self.model,
            "max_tokens": self.max_tokens,
            "temperature": request.temperature,
            "system": request.system_prompt,
            "messages": [{"role": "user", "content": request.user_prompt}],
        }

        data = _post_json(
            url=url,
            headers=headers,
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
