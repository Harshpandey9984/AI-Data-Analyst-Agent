"""LangGraph agent runner supporting Configs A, B, C, and D with injectable LLM.

Flow (Configs B, C, D):
    agent -> tools -> agent -> (on submit_answer in D: verify -> agent once or END)
    Plain-text reply -> nudge -> agent (counts toward MAX_STEPS)
    MAX_STEPS exceeded -> status='failed' honestly
    2nd verification failure -> status='failed' honestly

Config A (baseline):
    Single LLM call with schema + terminal tools (no loop, no semantic layer, no verify).
    If submit_answer is called, executes SQL once through the exact same 3-layer safety stack.
"""

from __future__ import annotations

import json
import time
import uuid
from typing import Any

from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
from langgraph.graph import END, START, StateGraph
from pydantic import ValidationError

from app.agent.llm import TokenUsage, estimate_cost_usd, extract_usage
from app.agent.prompts import build_system_prompt
from app.agent.state import AgentState
from app.checks.verify import verify_submission
from app.config import Settings
from app.db.connection import ReadOnlyDB, SQLValidationError
from app.schemas import (
    AskClarificationArgs,
    AskResponse,
    Claim,
    ConfigName,
    RefuseArgs,
    SubmitAnswerArgs,
    ToolCallRecord,
)
from app.tools.finish import TERMINAL_TOOL_NAMES, build_finish_tools
from app.tools.forecast import build_forecast_trend_tool
from app.tools.metrics import build_get_metric_definitions_tool
from app.tools.schema import build_get_schema_tool
from app.tools.sql import RunContext, build_run_sql_tool
from app.tools.stats import build_summary_statistics_tool


def _compose_user_question(
    question: str,
    original_question: str | None,
    clarification: str | None,
) -> str:
    if original_question and clarification:
        return (
            f"Original question: {original_question}\n"
            f"User clarification: {clarification}\n"
            f"Follow-up: {question}"
        )
    return question


def _build_tools(config: ConfigName, db: ReadOnlyDB | None, ctx: RunContext, settings: Settings) -> list[Any]:
    finish_tools = build_finish_tools()
    if config == "A":
        return finish_tools
    tools: list[Any] = [build_get_schema_tool(db)]
    if db is not None:
        tools.append(build_run_sql_tool(db, ctx, max_rows=settings.max_result_rows))
        tools.append(build_summary_statistics_tool(db, ctx, max_analysis_rows=settings.max_analysis_rows))
        tools.append(build_forecast_trend_tool(db, ctx, max_analysis_rows=settings.max_analysis_rows))
    if config in {"C", "D"}:
        tools.append(build_get_metric_definitions_tool())
    tools.extend(finish_tools)
    return tools


def _parse_submit_args(raw_args: dict[str, Any]) -> SubmitAnswerArgs:
    claims = [Claim.model_validate(c) for c in (raw_args.get("claims") or [])]
    return SubmitAnswerArgs(
        answer=raw_args.get("answer", ""),
        sql=raw_args.get("sql", ""),
        assumptions=raw_args.get("assumptions") or [],
        claims=claims,
    )


def run_agent(
    question: str,
    llm: Any,
    settings: Settings,
    *,
    db: ReadOnlyDB | None = None,
    config: ConfigName = "D",
    original_question: str | None = None,
    clarification: str | None = None,
) -> AskResponse:
    """Run one question end-to-end with an injected LLM (safe for offline fake-LLM testing)."""
    run_id = uuid.uuid4().hex[:12]
    start = time.perf_counter()
    ctx = RunContext()
    trace: list[ToolCallRecord] = []
    total_usage = TokenUsage()
    verification_rejected = False

    tools = _build_tools(config, db, ctx, settings)
    tool_map = {t.name: t for t in tools}
    bound_llm = llm.bind_tools(tools) if hasattr(llm, "bind_tools") else llm

    user_text = _compose_user_question(question, original_question, clarification)
    sys_msg = SystemMessage(content=build_system_prompt(config))
    initial_messages = [sys_msg, HumanMessage(content=user_text)]

    def _finish_response(
        *,
        status: str,
        answer: str | None = None,
        sql: str | None = None,
        assumptions: list[str] | None = None,
        warnings: list[str] | None = None,
        evidence_level: str | None = None,
        clarification_question: str | None = None,
        clarification_options: list[str] | None = None,
        refusal_reason: str | None = None,
        failure_reason: str | None = None,
        steps: int = 0,
    ) -> AskResponse:
        elapsed_ms = round((time.perf_counter() - start) * 1000.0, 2)
        cost = estimate_cost_usd(total_usage, settings)
        resp = AskResponse(
            run_id=run_id,
            status=status,  # type: ignore[arg-type]
            answer=answer,
            sql=sql,
            assumptions=assumptions or [],
            warnings=warnings or [],
            evidence_level=evidence_level,  # type: ignore[arg-type]
            clarification_question=clarification_question,
            clarification_options=clarification_options or [],
            refusal_reason=refusal_reason,
            failure_reason=failure_reason,
            steps=steps,
            latency_ms=elapsed_ms,
            input_tokens=total_usage.input_tokens,
            output_tokens=total_usage.output_tokens,
            cache_read_tokens=total_usage.cache_read_tokens,
            cache_write_tokens=total_usage.cache_write_tokens,
            estimated_cost_usd=cost,
            trace=trace,
            config=config,
            model=settings.anthropic_model,
        )
        # Stash verification metadata for eval scorer if caller inspects dynamically
        return resp

    # --- Config A: Single-call baseline (no loop, no semantic layer, no verification) ---
    if config == "A":
        try:
            ai_msg = bound_llm.invoke(initial_messages)
        except Exception as exc:
            return _finish_response(
                status="failed",
                failure_reason=f"LLM error: {type(exc).__name__}",
                steps=1,
            )
        total_usage = total_usage + extract_usage(ai_msg)
        calls = list(getattr(ai_msg, "tool_calls", None) or [])
        if not calls:
            return _finish_response(
                status="failed",
                failure_reason="Baseline did not call a terminal tool.",
                steps=1,
            )
        tc = calls[0]
        name = tc["name"]
        args = tc.get("args") or {}
        if name == "ask_clarification":
            try:
                p = AskClarificationArgs.model_validate(args)
                trace.append(ToolCallRecord(tool=name, args=args, status="ok", summary="Clarification requested"))
                return _finish_response(
                    status="needs_clarification",
                    clarification_question=p.question,
                    clarification_options=p.options,
                    steps=1,
                )
            except ValidationError as exc:
                return _finish_response(status="failed", failure_reason=str(exc), steps=1)
        if name == "refuse":
            try:
                p = RefuseArgs.model_validate(args)
                trace.append(ToolCallRecord(tool=name, args=args, status="ok", summary="Refused"))
                return _finish_response(status="refused", refusal_reason=p.reason, steps=1)
            except ValidationError as exc:
                return _finish_response(status="failed", failure_reason=str(exc), steps=1)
        if name == "submit_answer":
            try:
                p = _parse_submit_args(args)
            except ValidationError as exc:
                return _finish_response(status="failed", failure_reason=str(exc), steps=1)
            if db is not None:
                try:
                    qres = db.execute_readonly(p.sql, max_rows=settings.max_result_rows)
                    ctx.record_query(p.sql, qres)
                    trace.append(
                        ToolCallRecord(tool="run_sql", args={"query": p.sql}, status="ok", summary=f"{qres.row_count} rows", duration_ms=qres.duration_ms)
                    )
                    return _finish_response(
                        status="answered",
                        answer=p.answer,
                        sql=qres.executed_sql,
                        assumptions=p.assumptions,
                        warnings=["Result truncated at row cap."] if qres.truncated else [],
                        evidence_level="medium",
                        steps=1,
                    )
                except SQLValidationError as exc:
                    trace.append(ToolCallRecord(tool="run_sql", args={"query": p.sql}, status="error", summary=exc.error_type))
                    return _finish_response(
                        status="failed",
                        sql=p.sql,
                        failure_reason=f"Baseline SQL rejected by safety guard: {exc.error_type}",
                        steps=1,
                    )
                except Exception as exc:
                    trace.append(ToolCallRecord(tool="run_sql", args={"query": p.sql}, status="error", summary=type(exc).__name__))
                    return _finish_response(
                        status="failed",
                        sql=p.sql,
                        failure_reason=f"Baseline SQL execution error: {type(exc).__name__}",
                        steps=1,
                    )
            trace.append(ToolCallRecord(tool=name, args=args, status="ok", summary="Submitted (no DB attached)"))
            return _finish_response(
                status="answered",
                answer=p.answer,
                sql=p.sql,
                assumptions=p.assumptions,
                evidence_level="medium",
                steps=1,
            )
        return _finish_response(status="failed", failure_reason=f"Baseline called non-terminal tool '{name}'.", steps=1)

    # --- Configs B, C, D: Explicit LangGraph StateGraph ---
    def agent_node(state: AgentState) -> dict[str, Any]:
        nonlocal total_usage
        next_step = state["steps"] + 1
        if next_step > settings.max_steps:
            return {
                "steps": state["steps"],
                "final_status": "failed",
                "failure_reason": f"Exceeded maximum LLM step limit ({settings.max_steps}).",
            }
        try:
            # Pass state["messages"] verbatim so signed Anthropic thinking blocks stay untouched.
            response = bound_llm.invoke(state["messages"])
        except Exception as exc:
            return {
                "steps": next_step,
                "final_status": "failed",
                "failure_reason": f"LLM invocation failed: {type(exc).__name__}",
            }
        total_usage = total_usage + extract_usage(response)
        return {"messages": [response], "steps": next_step}

    def tools_node(state: AgentState) -> dict[str, Any]:
        last = state["messages"][-1]
        tool_calls = list(getattr(last, "tool_calls", None) or [])
        new_msgs: list[ToolMessage] = []
        final_status: str | None = None
        final_payload: dict[str, Any] | None = None

        for tc in tool_calls:
            tname = tc["name"]
            targs = tc.get("args") or {}
            tid = tc.get("id") or uuid.uuid4().hex[:8]
            t0 = time.perf_counter()

            # Ensure EVERY tool_call receives a matching ToolMessage
            if tname not in tool_map:
                err_json = json.dumps(
                    {
                        "ok": False,
                        "error_type": "unknown_tool",
                        "message": f"Tool '{tname}' is not available in config {config}.",
                        "hint": f"Use one of: {', '.join(sorted(tool_map))}.",
                    }
                )
                trace.append(ToolCallRecord(tool=tname, args=targs, status="error", summary="unknown_tool"))
                new_msgs.append(ToolMessage(content=err_json, tool_call_id=tid, name=tname))
                continue

            raw_out = tool_map[tname].invoke(targs)
            dur_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            out_str = raw_out if isinstance(raw_out, str) else json.dumps(raw_out)
            try:
                parsed = json.loads(out_str)
                ok = bool(parsed.get("ok", True))
                summary = parsed.get("error_type") if not ok else (
                    parsed.get("terminal") or f"{parsed.get('row_count', 'ok')}"
                )
            except Exception:
                parsed = {}
                ok = True
                summary = "ok"

            trace.append(ToolCallRecord(tool=tname, args=targs, status="ok" if ok else "error", summary=str(summary), duration_ms=dur_ms))
            new_msgs.append(ToolMessage(content=out_str, tool_call_id=tid, name=tname))

            if tname in TERMINAL_TOOL_NAMES and ok and final_status is None:
                final_payload = {"tool": tname, "payload": parsed.get("payload", {})}
                if tname == "ask_clarification":
                    final_status = "needs_clarification"
                elif tname == "refuse":
                    final_status = "refused"
                elif tname == "submit_answer":
                    final_status = "pending_verify" if config == "D" else "answered"

        return {
            "messages": new_msgs,
            "final_status": final_status,
            "final_payload": final_payload,
        }

    def nudge_node(state: AgentState) -> dict[str, Any]:
        return {
            "messages": [
                HumanMessage(
                    content=(
                        "Please do not end with plain text. Call exactly one terminal tool: "
                        "`submit_answer`, `ask_clarification`, or `refuse`."
                    )
                )
            ]
        }

    def verify_node(state: AgentState) -> dict[str, Any]:
        nonlocal verification_rejected
        payload_dict = (state.get("final_payload") or {}).get("payload") or {}
        submission = SubmitAnswerArgs.model_validate(payload_dict)
        result = verify_submission(submission, ctx)
        attempts = state["verify_attempts"] + 1

        if result.passed:
            return {
                "verify_attempts": attempts,
                "final_status": "answered",
                "warnings": result.warnings,
                "evidence_level": result.evidence_level,
            }

        verification_rejected = True
        if attempts >= 2:
            return {
                "verify_attempts": attempts,
                "final_status": "failed",
                "warnings": result.warnings,
                "failure_reason": "Verification failed twice: " + "; ".join(result.errors),
            }

        # 1st failure: send deterministic feedback back to the agent once
        feedback = (
            "VERIFICATION FAILED. Fix these issues and call `submit_answer` again "
            "(if a second verification fails, the run ends as failed):\n- "
            + "\n- ".join(result.errors)
        )
        return {
            "verify_attempts": attempts,
            "verification_rejected": True,
            "final_status": None,
            "final_payload": None,
            "messages": [HumanMessage(content=feedback)],
        }

    def route_after_agent(state: AgentState) -> str:
        if state.get("final_status") == "failed":
            return END
        last = state["messages"][-1]
        if isinstance(last, AIMessage) and getattr(last, "tool_calls", None):
            return "tools"
        if state["steps"] >= settings.max_steps:
            return END
        return "nudge"

    def route_after_tools(state: AgentState) -> str:
        st = state.get("final_status")
        if st == "pending_verify":
            return "verify"
        if st in {"answered", "needs_clarification", "refused", "failed"}:
            return END
        return "agent"

    def route_after_verify(state: AgentState) -> str:
        if state.get("final_status") in {"answered", "failed"}:
            return END
        return "agent"

    graph = StateGraph(AgentState)
    graph.add_node("agent", agent_node)
    graph.add_node("tools", tools_node)
    graph.add_node("nudge", nudge_node)
    graph.add_node("verify", verify_node)

    graph.add_edge(START, "agent")
    graph.add_conditional_edges("agent", route_after_agent, {"tools": "tools", "nudge": "nudge", END: END})
    graph.add_edge("nudge", "agent")
    graph.add_conditional_edges("tools", route_after_tools, {"verify": "verify", "agent": "agent", END: END})
    graph.add_conditional_edges("verify", route_after_verify, {"agent": "agent", END: END})

    app = graph.compile()
    init_state: AgentState = {
        "messages": initial_messages,
        "steps": 0,
        "verify_attempts": 0,
        "verification_rejected": False,
        "final_status": None,
        "final_payload": None,
        "warnings": [],
        "evidence_level": None,
        "failure_reason": None,
    }
    final_state = app.invoke(init_state, config={"recursion_limit": settings.max_steps * 4 + 10})

    st = final_state.get("final_status")
    steps = int(final_state.get("steps", 0))
    fp = (final_state.get("final_payload") or {}).get("payload") or {}

    if st == "answered":
        ev = final_state.get("evidence_level")
        if ev is None:
            # Configs B & C do not run verify.py; set deterministic neutral level
            ev = "medium" if fp.get("assumptions") else "medium"
        return _finish_response(
            status="answered",
            answer=fp.get("answer"),
            sql=fp.get("sql"),
            assumptions=fp.get("assumptions", []),
            warnings=final_state.get("warnings", []),
            evidence_level=ev,
            steps=steps,
        )
    if st == "needs_clarification":
        return _finish_response(
            status="needs_clarification",
            clarification_question=fp.get("question"),
            clarification_options=fp.get("options", []),
            steps=steps,
        )
    if st == "refused":
        return _finish_response(
            status="refused",
            refusal_reason=fp.get("reason"),
            steps=steps,
        )

    reason = final_state.get("failure_reason") or f"Ended without terminal tool call (steps={steps})."
    return _finish_response(status="failed", failure_reason=reason, warnings=final_state.get("warnings", []), steps=steps)
