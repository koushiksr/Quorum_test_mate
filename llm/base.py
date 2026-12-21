"""Core protocol, request/response contracts, and helpers for LLM access."""

from __future__ import annotations

from typing import Any, Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field

ModelTier = Literal["strong", "cheap"]


class LLMError(RuntimeError):
    """Raised when an LLM provider call is misconfigured, fails, or returns malformed data."""


class LLMRequest(BaseModel):
    """Provider-agnostic request passed through the single LLMClient interface."""

    model_config = ConfigDict(extra="forbid")

    system_prompt: str = Field(min_length=1)
    user_prompt: str = Field(min_length=1)
    response_schema: dict[str, Any] | None = None
    temperature: float = Field(default=0.0, ge=0.0, le=2.0)


class LLMResponse(BaseModel):
    """Provider-agnostic response returned with usage metadata for the run log."""

    model_config = ConfigDict(extra="forbid")

    content: str
    model_used: str = Field(min_length=1)
    input_tokens: int = Field(default=0, ge=0)
    output_tokens: int = Field(default=0, ge=0)
    token_cost: float = Field(default=0.0, ge=0.0)


class ToolCallRequest(BaseModel):
    """Single tool call emitted by a tool-capable LLM turn."""

    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1)
    name: str = Field(min_length=1)
    args: dict[str, Any] = Field(default_factory=dict)


class LLMToolTurn(BaseModel):
    """Response from one tool-enabled chat turn (used by ReAct agents)."""

    model_config = ConfigDict(extra="forbid")

    content: str = ""
    tool_calls: list[ToolCallRequest] = Field(default_factory=list)
    model_used: str = Field(min_length=1)
    input_tokens: int = Field(default=0, ge=0)
    output_tokens: int = Field(default=0, ge=0)
    token_cost: float = Field(default=0.0, ge=0.0)


class LLMClient(Protocol):
    """Minimal model interface so Testmate can swap providers or internal models."""

    def generate(self, request: LLMRequest) -> LLMResponse: ...

    def generate_with_tools(
        self,
        *,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        temperature: float = 0.0,
    ) -> LLMToolTurn: ...


def compute_token_cost(
    *,
    input_tokens: int,
    output_tokens: int,
    input_cost_per_1m: float = 0.0,
    output_cost_per_1m: float = 0.0,
) -> float:
    """Compute USD cost from token counts and configured per-1M pricing."""
    cost = (
        (input_tokens / 1_000_000.0) * input_cost_per_1m
        + (output_tokens / 1_000_000.0) * output_cost_per_1m
    )
    return round(max(0.0, cost), 8)
