"""LangGraph agent state preserving full message content (including adaptive thinking blocks)."""

from __future__ import annotations

from typing import Annotated, Any
from typing_extensions import TypedDict

from langchain_core.messages import AnyMessage
from langgraph.graph.message import add_messages


class AgentState(TypedDict):
    messages: Annotated[list[AnyMessage], add_messages]
    steps: int
    verify_attempts: int
    verification_rejected: bool
    final_status: str | None
    final_payload: dict[str, Any] | None
    warnings: list[str]
    evidence_level: str | None
    failure_reason: str | None
