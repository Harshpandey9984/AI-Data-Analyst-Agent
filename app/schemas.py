"""Typed Pydantic contracts shared across the agent, tools, verifier, API, and eval."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

AgentStatus = Literal["answered", "needs_clarification", "refused", "failed"]
EvidenceLevel = Literal["high", "medium", "low"]
ConfigName = Literal["A", "B", "C", "D"]


class Claim(BaseModel):
    """Links a numeric value stated in the final answer to its exact SQL/tool cell."""

    model_config = ConfigDict(extra="forbid")

    label: str = Field(..., min_length=1, max_length=200)
    stated_value: float | int = Field(..., description="Numeric value cited in the answer prose.")
    unit: Literal["none", "percent", "thousands", "millions", "days", "brl"] = "none"
    source_sql: str = Field(..., min_length=1, description="Exact SQL query that produced this cell.")
    row_index: int = Field(default=0, ge=0, description="0-based row index in the tool result.")
    column: str = Field(..., min_length=1, description="Column name in the tool result.")


class SubmitAnswerArgs(BaseModel):
    """Terminal tool payload for an answered question."""

    model_config = ConfigDict(extra="forbid")

    answer: str = Field(..., min_length=1, max_length=4000)
    sql: str = Field(..., min_length=1, max_length=8000)
    assumptions: list[str] = Field(default_factory=list)
    claims: list[Claim] = Field(default_factory=list)


class AskClarificationArgs(BaseModel):
    """Terminal tool payload when a question is ambiguous."""

    model_config = ConfigDict(extra="forbid")

    question: str = Field(..., min_length=1, max_length=1000)
    options: list[str] = Field(default_factory=list, max_length=6)


class RefuseArgs(BaseModel):
    """Terminal tool payload when data cannot answer or request is unsafe."""

    model_config = ConfigDict(extra="forbid")

    reason: str = Field(..., min_length=1, max_length=1000)


class ToolError(BaseModel):
    """Structured error returned to the LLM so it can self-correct."""

    error_type: str
    message: str
    hint: str


class QueryResult(BaseModel):
    """Structured result from read-only SQL execution."""

    columns: list[str]
    rows: list[dict[str, Any]]
    row_count: int
    truncated: bool = False
    duration_ms: float = 0.0
    executed_sql: str


class ToolCallRecord(BaseModel):
    """Trace entry recorded for every tool invocation."""

    tool: str
    args: dict[str, Any]
    status: Literal["ok", "error"]
    summary: str
    duration_ms: float = 0.0


class VerificationResult(BaseModel):
    """Deterministic output of app/checks/verify.py."""

    passed: bool
    errors: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    evidence_level: EvidenceLevel = "medium"


class AskRequest(BaseModel):
    """Public POST /ask contract with strict length caps."""

    model_config = ConfigDict(extra="forbid")

    question: str = Field(..., min_length=1, max_length=500)
    original_question: str | None = Field(default=None, max_length=500)
    clarification: str | None = Field(default=None, max_length=500)


class AskResponse(BaseModel):
    """Public POST /ask response."""

    run_id: str
    status: AgentStatus
    answer: str | None = None
    sql: str | None = None
    assumptions: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    evidence_level: EvidenceLevel | None = None
    clarification_question: str | None = None
    clarification_options: list[str] = Field(default_factory=list)
    refusal_reason: str | None = None
    failure_reason: str | None = None
    steps: int = 0
    latency_ms: float = 0.0
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    estimated_cost_usd: float = 0.0
    trace: list[ToolCallRecord] = Field(default_factory=list)
    config: ConfigName = "D"
    model: str = "claude-sonnet-5-6"
