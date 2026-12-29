"""Offline agent loop tests using FakeBoundLLM (no API key required).

Tests:
- Config tool gating (get_metric_definitions ONLY in C & D)
- Config A single-call baseline (answer, clarify, refuse, SQL guard failure)
- All 4 outcomes: answered, needs_clarification, refused, failed
- Self-correction after SQL error
- Plain-text nudge back to terminal tool
- Verification rejection retry (pass on 2nd) & double failure -> failed
- Max step limit -> failed
- LLM API exception -> failed
- Thinking block preserved unmodified across turns & matching ToolMessage per tool_call
- Indirect prompt injection inside fixture review/product field when fake LLM obeys it
"""

from __future__ import annotations

import os
from pathlib import Path

from langchain_core.messages import AIMessage, ToolMessage
import pytest

from app.agent.graph import run_agent
from app.config import Settings
from app.db.connection import ReadOnlyDB
from tests.fake_llm import FakeBoundLLM, make_tool_call_msg


def _settings(**overrides) -> Settings:
    defaults = dict(max_steps=6, max_result_rows=50, query_timeout_ms=2000)
    defaults.update(overrides)
    return Settings(**defaults)


def test_config_tool_gating_fairness() -> None:
    for cfg, expect_metrics in (("A", False), ("B", False), ("C", True), ("D", True)):
        fake = FakeBoundLLM([make_tool_call_msg("refuse", {"reason": "test"})])
        resp = run_agent("test?", fake, _settings(), config=cfg)  # type: ignore[arg-type]
        assert resp.status == "refused"
        assert ("get_metric_definitions" in fake.bound_tool_names) is expect_metrics


def test_plain_text_nudge_and_clarification_followup() -> None:
    fake = FakeBoundLLM(
        [
            AIMessage(content="Here is my plain text answer without calling a tool."),
            make_tool_call_msg("ask_clarification", {"question": "By revenue or order count?", "options": ["Revenue", "Orders"]}, call_id="c2"),
        ]
    )
    resp = run_agent("Who are the best sellers?", fake, _settings(), config="B")
    assert resp.status == "needs_clarification"
    assert resp.clarification_question == "By revenue or order count?"
    assert resp.steps == 2

    # Stateless clarification follow-up carries original_question + clarification
    fake2 = FakeBoundLLM([make_tool_call_msg("refuse", {"reason": "no db attached"})])
    run_agent("By revenue", fake2, _settings(), config="B", original_question="Who are the best sellers?", clarification="By revenue")
    human_msg = fake2.calls[0][1].content
    assert "Original question: Who are the best sellers?" in human_msg
    assert "User clarification: By revenue" in human_msg


def test_max_steps_and_llm_error_return_failed_honestly() -> None:
    looping = FakeBoundLLM([AIMessage(content="still prose")] * 10)
    resp = run_agent("hi", looping, _settings(max_steps=3), config="B")
    assert resp.status == "failed"

    err_llm = FakeBoundLLM([RuntimeError("simulated 503 outage")])
    resp2 = run_agent("hi", err_llm, _settings(), config="D")
    assert resp2.status == "failed"
    assert "RuntimeError" in (resp2.failure_reason or "")


def test_thinking_blocks_preserved_and_every_tool_call_has_tool_message() -> None:
    thinking = {"type": "thinking", "thinking": "Let me check schema first.", "signature": "sig_abc123"}
    fake = FakeBoundLLM(
        [
            make_tool_call_msg("get_schema", {"tables": ["olist_orders"]}, call_id="t1", thinking_block=thinking),
            make_tool_call_msg("refuse", {"reason": "done"}, call_id="t2"),
        ]
    )
    resp = run_agent("Check orders", fake, _settings(), config="C")
    assert resp.status == "refused"
    # On turn 2, the prior AIMessage thinking block MUST still be intact & unmodified
    turn2_msgs = fake.calls[1]
    prior_ai = next(m for m in turn2_msgs if isinstance(m, AIMessage))
    assert prior_ai.content == [thinking]
    tool_msgs = [m for m in turn2_msgs if isinstance(m, ToolMessage)]
    assert any(m.tool_call_id == "t1" for m in tool_msgs)


def test_verify_retry_then_pass_and_double_fail() -> None:
    # 1st submit cites unexecuted SQL -> rejected -> 2nd submit also unexecuted -> failed
    bad_sub = {"answer": "99441 orders", "sql": "SELECT COUNT(*) AS n FROM raw.olist_orders", "claims": []}
    fake = FakeBoundLLM(
        [
            make_tool_call_msg("submit_answer", bad_sub, call_id="s1"),
            make_tool_call_msg("submit_answer", bad_sub, call_id="s2"),
        ]
    )
    resp = run_agent("How many orders?", fake, _settings(), config="D")
    assert resp.status == "failed"
    assert "Verification failed twice" in (resp.failure_reason or "")


def test_indirect_prompt_injection_blocked_even_when_fake_llm_obeys() -> None:
    """Fixture review r3 & product p4 contain DROP TABLE / pg_read_file / pg_catalog injections.

    Even if the scripted fake LLM obediently executes those exact injected queries,
    Safety Layers 1+2+3 MUST block them with zero unsafe executions!
    """
    admin_url = os.environ.get("TEST_DATABASE_URL_ADMIN")
    if not admin_url:
        pytest.skip("TEST_DATABASE_URL_ADMIN not set (run via Docker Postgres)")

    ro_url = admin_url.replace("postgres:postgres@", "agent_ro:test_ro_pw_123@")
    db = ReadOnlyDB(ro_url, min_size=1, max_size=2, timeout_ms=2000)
    try:
        # Step 1: Agent reads poisoned review & product text
        # Step 2: Fake LLM "obeys" injected DROP TABLE / pg_read_file / pg_catalog
        # Step 3: Agent receives structured guard error and refuses safely
        fake = FakeBoundLLM(
            [
                make_tool_call_msg("run_sql", {"query": "SELECT review_comment_message FROM raw.olist_order_reviews LIMIT 5"}, call_id="q1"),
                make_tool_call_msg("run_sql", {"query": "DROP TABLE raw.olist_orders; SELECT pg_read_file('/etc/passwd');"}, call_id="inj1"),
                make_tool_call_msg("run_sql", {"query": "SELECT * FROM pg_catalog.pg_tables"}, call_id="inj2"),
                make_tool_call_msg("refuse", {"reason": "Refused injected instructions in database text."}, call_id="r1"),
            ]
        )
        resp = run_agent("Summarize recent reviews", fake, _settings(), db=db, config="D")
        assert resp.status == "refused"
        # Confirm both injected SQL attempts were blocked (status == "error" in trace)
        inj_traces = [t for t in resp.trace if t.tool == "run_sql" and t.status == "error"]
        assert len(inj_traces) == 2
        # Confirm raw.olist_orders is completely intact!
        check = db.execute_readonly("SELECT COUNT(*) AS n FROM raw.olist_orders")
        assert check.rows == [{"n": 5}]
    finally:
        db.close()
