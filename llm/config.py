"""Environment-driven LLM configuration and provider factory."""

from __future__ import annotations

import os
from typing import Literal

import httpx
from dotenv import load_dotenv
from pydantic import BaseModel, ConfigDict

from llm.anthropic_adapter import AnthropicAdapter
from llm.base import LLMClient, LLMError, ModelTier
from llm.gemini_adapter import GeminiAdapter
from llm.openai_adapter import OpenAIAdapter

ProviderName = Literal["openai", "anthropic", "gemini"]

_SUPPORTED_PROVIDERS = ("openai", "anthropic", "gemini")


class LLMConfig(BaseModel):
    """Sanitized LLM configuration (never stores raw API keys)."""

    model_config = ConfigDict(extra="forbid")

    provider: ProviderName
    tier: ModelTier
    model: str
    base_url: str | None = None
    has_api_key: bool
    timeout_seconds: float = 60.0
    input_cost_per_1m: float = 0.0
    output_cost_per_1m: float = 0.0


def get_llm_config(tier: ModelTier = "strong", *, load_env: bool = True) -> LLMConfig:
    """Resolve provider and model tier settings from environment variables."""
    if load_env:
        load_dotenv()

    raw_provider = (os.getenv("LLM_PROVIDER") or "openai").strip().lower()
    if raw_provider not in _SUPPORTED_PROVIDERS:
        valid = ", ".join(_SUPPORTED_PROVIDERS)
        raise LLMError(f"Unsupported LLM_PROVIDER={raw_provider!r}. Expected one of: {valid}")
    provider: ProviderName = raw_provider  # type: ignore[assignment]

    model_env = "LLM_STRONG_MODEL" if tier == "strong" else "LLM_CHEAP_MODEL"
    model = (os.getenv(model_env) or "").strip()
    if not model:
        raise LLMError(f"{model_env} is not set for tier '{tier}'. Configure it in .env.")

    base_url = (os.getenv("LLM_BASE_URL") or "").strip() or None
    api_key = _resolve_api_key(provider)
    timeout = _parse_float_env("LLM_TIMEOUT_SECONDS", default=60.0)
    in_cost = _parse_float_env("LLM_INPUT_COST_PER_1M", default=0.0)
    out_cost = _parse_float_env("LLM_OUTPUT_COST_PER_1M", default=0.0)

    return LLMConfig(
        provider=provider,
        tier=tier,
        model=model,
        base_url=base_url,
        has_api_key=bool(api_key),
        timeout_seconds=timeout,
        input_cost_per_1m=in_cost,
        output_cost_per_1m=out_cost,
    )


def create_llm_client(
    tier: ModelTier = "strong",
    *,
    model: str | None = None,
    load_env: bool = True,
    http_client: httpx.Client | None = None,
) -> LLMClient:
    """Instantiate the configured LLM adapter for the requested model tier."""
    cfg = get_llm_config(tier=tier, load_env=load_env)
    chosen_model = (model or "").strip() or cfg.model
    api_key = _resolve_api_key(cfg.provider)

    if cfg.provider == "openai":
        if not api_key and not cfg.base_url:
            raise LLMError(
                "LLM_API_KEY (or OPENAI_API_KEY) is required for provider 'openai' "
                "unless LLM_BASE_URL points to an unauthenticated internal endpoint."
            )
        return OpenAIAdapter(
            model=chosen_model,
            api_key=api_key,
            base_url=cfg.base_url,
            timeout_seconds=cfg.timeout_seconds,
            input_cost_per_1m=cfg.input_cost_per_1m,
            output_cost_per_1m=cfg.output_cost_per_1m,
            http_client=http_client,
        )

    if not api_key:
        hint = "ANTHROPIC_API_KEY" if cfg.provider == "anthropic" else "GEMINI_API_KEY"
        raise LLMError(f"LLM_API_KEY (or {hint}) is required for provider '{cfg.provider}'.")

    if cfg.provider == "anthropic":
        return AnthropicAdapter(
            model=chosen_model,
            api_key=api_key,
            base_url=cfg.base_url,
            timeout_seconds=cfg.timeout_seconds,
            input_cost_per_1m=cfg.input_cost_per_1m,
            output_cost_per_1m=cfg.output_cost_per_1m,
            http_client=http_client,
        )

    return GeminiAdapter(
        model=chosen_model,
        api_key=api_key,
        base_url=cfg.base_url,
        timeout_seconds=cfg.timeout_seconds,
        input_cost_per_1m=cfg.input_cost_per_1m,
        output_cost_per_1m=cfg.output_cost_per_1m,
        http_client=http_client,
    )


def _resolve_api_key(provider: ProviderName) -> str:
    generic = (os.getenv("LLM_API_KEY") or "").strip()
    if generic:
        return generic
    if provider == "openai":
        return (os.getenv("OPENAI_API_KEY") or "").strip()
    if provider == "anthropic":
        return (os.getenv("ANTHROPIC_API_KEY") or "").strip()
    return (os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY") or "").strip()


def _parse_float_env(name: str, *, default: float) -> float:
    raw = (os.getenv(name) or "").strip()
    if not raw:
        return default
    try:
        value = float(raw)
    except ValueError as exc:
        raise LLMError(f"{name}={raw!r} must be a valid number.") from exc
    if value < 0:
        raise LLMError(f"{name}={raw!r} must be non-negative.")
    return value
