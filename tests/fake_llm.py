"""Scripted deterministic fake LLM for 100% offline tests (no API key needed)."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from langchain_core.messages import AIMessage


class FakeBoundLLM:
    """Mimics a tool-bound LangChain chat model with scripted replies."""

    def __init__(
        self,
        script: list[AIMessage | Exception] | Callable[[list[Any]], AIMessage],
    ) -> None:
        self._script = script
        self.calls: list[list[Any]] = []
        self.bound_tool_names: list[str] = []
        self._idx = 0

    def bind_tools(self, tools: list[Any]) -> FakeBoundLLM:
        self.bound_tool_names = [t.name for t in tools]
        return self

    def invoke(self, messages: list[Any]) -> AIMessage:
        # Store shallow copy so tests can verify thinking blocks & tool_use/tool_result pairing
        self.calls.append(list(messages))
        if callable(self._script):
            return self._script(messages)
        if self._idx >= len(self._script):
            return AIMessage(content="No more scripted responses.")
        item = self._script[self._idx]
        self._idx += 1
        if isinstance(item, Exception):
            raise item
        return item


def make_tool_call_msg(
    name: str,
    args: dict[str, Any],
    *,
    call_id: str = "tc_1",
    input_tokens: int = 100,
    output_tokens: int = 40,
    thinking_block: dict[str, Any] | None = None,
) -> AIMessage:
    content: Any = [thinking_block] if thinking_block else ""
    return AIMessage(
        content=content,
        tool_calls=[{"name": name, "args": args, "id": call_id, "type": "tool_call"}],
        usage_metadata={
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
            "total_tokens": input_tokens + output_tokens,
        },
    )
