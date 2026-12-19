"""OpenAI and OpenAI-compatible (internal / vLLM / Ollama) adapter."""

from __future__ import annotations

from typing import Any

import httpx

from llm.base import LLMError, LLMRequest, LLMResponse, compute_token_cost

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

    def generate(self, request: LLMRequest) -> LLMResponse:
        """Send a chat completion request and return text with usage metadata."""
        url = f"{self.base_url}/chat/completions"
        headers: dict[str, str] = {"Content-Type": "application/json"}
        if self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"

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
            url=url,
            headers=headers,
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
