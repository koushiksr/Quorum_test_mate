"""Google Gemini REST API adapter."""

from __future__ import annotations

from typing import Any

import httpx

from llm.base import LLMError, LLMRequest, LLMResponse, compute_token_cost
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

    def generate(self, request: LLMRequest) -> LLMResponse:
        """Send a generateContent request and return text with usage metadata."""
        url = f"{self.base_url}/v1beta/models/{self.model}:generateContent"
        headers = {
            "Content-Type": "application/json",
            "x-goog-api-key": self._api_key,
        }
        generation_config: dict[str, Any] = {"temperature": request.temperature}
        if request.response_schema is not None:
            generation_config["responseMimeType"] = "application/json"

        payload: dict[str, Any] = {
            "system_instruction": {"parts": [{"text": request.system_prompt}]},
            "contents": [{"role": "user", "parts": [{"text": request.user_prompt}]}],
            "generationConfig": generation_config,
        }

        data = _post_json(
            url=url,
            headers=headers,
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
