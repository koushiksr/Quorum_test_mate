"""Thin LangChain BaseChatModel adapter wrapping Testmate's single LLMClient interface."""

from __future__ import annotations

import json
from collections.abc import Sequence
from typing import Any

from langchain_core.callbacks import CallbackManagerForLLMRun
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.tools import BaseTool
from langchain_core.utils.function_calling import convert_to_openai_tool
from pydantic import PrivateAttr

from llm.base import LLMClient


class LLMClientChatModel(BaseChatModel):
    """Bridges our provider-agnostic LLMClient into langgraph.prebuilt.create_react_agent."""

    temperature: float = 0.0
    _client: LLMClient = PrivateAttr()
    _bound_tools: list[dict[str, Any]] = PrivateAttr(default_factory=list)
    _model_used: str | None = PrivateAttr(default=None)
    _input_tokens: int = PrivateAttr(default=0)
    _output_tokens: int = PrivateAttr(default=0)
    _token_cost: float = PrivateAttr(default=0.0)

    def __init__(self, client: LLMClient, *, temperature: float = 0.0, **kwargs: Any) -> None:
        super().__init__(temperature=temperature, **kwargs)
        self._client = client

    @property
    def _llm_type(self) -> str:
        return "testmate-llm-client"

    def usage_summary(self) -> tuple[str | None, int, int, float]:
        """Return cumulative usage accumulated across all ReAct turns."""
        return (self._model_used, self._input_tokens, self._output_tokens, self._token_cost)

    def bind_tools(
        self,
        tools: Sequence[dict[str, Any] | type | BaseTool | Any],
        **kwargs: Any,
    ) -> LLMClientChatModel:
        """Return a clone carrying OpenAI-style tool schemas."""
        clone = LLMClientChatModel(self._client, temperature=self.temperature)
        clone._bound_tools = [convert_to_openai_tool(t) for t in tools]
        clone._model_used = self._model_used
        clone._input_tokens = self._input_tokens
        clone._output_tokens = self._output_tokens
        clone._token_cost = self._token_cost
        clone._shared_usage = self  # type: ignore[attr-defined]
        return clone

    def _generate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: CallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> ChatResult:
        del stop, run_manager, kwargs
        payload_messages = _to_openai_messages(messages)
        turn = self._client.generate_with_tools(
            messages=payload_messages,
            tools=self._bound_tools,
            temperature=self.temperature,
        )
        target = getattr(self, "_shared_usage", self)
        target._model_used = turn.model_used
        target._input_tokens += turn.input_tokens
        target._output_tokens += turn.output_tokens
        target._token_cost = round(target._token_cost + turn.token_cost, 8)

        ai_msg = AIMessage(
            content=turn.content,
            tool_calls=[
                {"id": c.id, "name": c.name, "args": c.args, "type": "tool_call"}
                for c in turn.tool_calls
            ],
            usage_metadata={
                "input_tokens": turn.input_tokens,
                "output_tokens": turn.output_tokens,
                "total_tokens": turn.input_tokens + turn.output_tokens,
            },
        )
        return ChatResult(generations=[ChatGeneration(message=ai_msg)])


def _to_openai_messages(messages: list[BaseMessage]) -> list[dict[str, Any]]:
    converted: list[dict[str, Any]] = []
    for msg in messages:
        if isinstance(msg, SystemMessage):
            converted.append({"role": "system", "content": str(msg.content)})
        elif isinstance(msg, HumanMessage):
            converted.append({"role": "user", "content": str(msg.content)})
        elif isinstance(msg, ToolMessage):
            converted.append(
                {
                    "role": "tool",
                    "tool_call_id": msg.tool_call_id,
                    "name": msg.name or "tool",
                    "content": str(msg.content),
                }
            )
        elif isinstance(msg, AIMessage):
            entry: dict[str, Any] = {"role": "assistant", "content": str(msg.content or "")}
            if msg.tool_calls:
                entry["tool_calls"] = [
                    {
                        "id": tc.get("id", ""),
                        "type": "function",
                        "function": {
                            "name": tc.get("name", ""),
                            "arguments": json.dumps(tc.get("args", {})),
                        },
                    }
                    for tc in msg.tool_calls
                ]
            converted.append(entry)
        else:
            converted.append({"role": "user", "content": str(msg.content)})
    return converted
