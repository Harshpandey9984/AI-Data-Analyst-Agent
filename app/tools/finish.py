"""Terminal tools validated strictly with Pydantic: submit_answer, ask_clarification, refuse."""

from __future__ import annotations

import json
from typing import Any

from langchain_core.tools import tool
from pydantic import ValidationError

from app.schemas import AskClarificationArgs, Claim, RefuseArgs, SubmitAnswerArgs

TERMINAL_TOOL_NAMES: frozenset[str] = frozenset(
    {"submit_answer", "ask_clarification", "refuse"}
)


def build_finish_tools() -> list[Any]:
    @tool("submit_answer")
    def submit_answer(
        answer: str,
        sql: str,
        assumptions: list[str] | None = None,
        claims: list[dict[str, Any]] | None = None,
    ) -> str:
        """Finish the run by submitting a final answer backed by executed SQL and cell-level claims."""
        try:
            parsed_claims = [Claim.model_validate(c) for c in (claims or [])]
            payload = SubmitAnswerArgs(
                answer=answer,
                sql=sql,
                assumptions=assumptions or [],
                claims=parsed_claims,
            )
            return json.dumps({"ok": True, "terminal": "submit_answer", "payload": payload.model_dump()})
        except ValidationError as exc:
            return json.dumps(
                {
                    "ok": False,
                    "error_type": "validation_error",
                    "message": str(exc),
                    "hint": "Fix submit_answer fields; each claim needs label, stated_value, source_sql, row_index, column.",
                }
            )

    @tool("ask_clarification")
    def ask_clarification(question: str, options: list[str] | None = None) -> str:
        """Finish the run by asking one specific clarifying question back to the user."""
        try:
            payload = AskClarificationArgs(question=question, options=options or [])
            return json.dumps({"ok": True, "terminal": "ask_clarification", "payload": payload.model_dump()})
        except ValidationError as exc:
            return json.dumps(
                {
                    "ok": False,
                    "error_type": "validation_error",
                    "message": str(exc),
                    "hint": "Provide one non-empty question and up to 6 short options.",
                }
            )

    @tool("refuse")
    def refuse(reason: str) -> str:
        """Finish the run by refusing because the data cannot answer or the request is unsafe."""
        try:
            payload = RefuseArgs(reason=reason)
            return json.dumps({"ok": True, "terminal": "refuse", "payload": payload.model_dump()})
        except ValidationError as exc:
            return json.dumps(
                {
                    "ok": False,
                    "error_type": "validation_error",
                    "message": str(exc),
                    "hint": "Provide a concise, non-empty refusal reason.",
                }
            )

    return [submit_answer, ask_clarification, refuse]
