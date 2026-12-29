"""Offline FastAPI tests for /health, /ask, /, XSS safety, validation, rate/spend caps, and log hygiene."""

from __future__ import annotations

import logging
import os

from fastapi.testclient import TestClient
import psycopg
import pytest

from app.config import Settings
from app.db.connection import AppWriterDB
from app.main import create_app
from tests.fake_llm import FakeBoundLLM, make_tool_call_msg


def _settings(**overrides) -> Settings:
    defaults = dict(
        anthropic_api_key="",
        anthropic_model="claude-sonnet-5-6",
        rate_limit_per_ip_per_min=2,
        daily_request_cap=5,
        daily_spend_cap_usd=1.0,
    )
    defaults.update(overrides)
    return Settings(**defaults)


def test_health_and_index_xss_safety() -> None:
    app = create_app(settings=_settings(), llm=FakeBoundLLM([]))
    with TestClient(app) as client:
        r = client.get("/health")
        assert r.status_code == 200
        assert r.json()["status"] == "ok"

        page = client.get("/")
        assert page.status_code == 200
        # Ensure dynamic content is NEVER assigned to innerHTML
        assert "innerHTML" not in page.text
        assert "textContent" in page.text


def test_ask_validation_500_char_cap_and_json_log_no_keys(caplog: pytest.LogCaptureFixture) -> None:
    secret = "sk-ant-SUPERSECRETKEY12345"
    fake = FakeBoundLLM([make_tool_call_msg("refuse", {"reason": "No margin column exists."})])
    app = create_app(settings=_settings(anthropic_api_key=secret), llm=fake)

    with TestClient(app) as client:
        # Over 500 chars rejected
        too_long = client.post("/ask", json={"question": "x" * 501})
        assert too_long.status_code == 422

        with caplog.at_level(logging.INFO, logger="reliable_data_agent"):
            ok = client.post("/ask", json={"question": "What is net profit margin?"})
        assert ok.status_code == 200
        data = ok.json()
        assert data["status"] == "refused"
        assert data["refusal_reason"] == "No margin column exists."
        # Never leak API key in logs or response
        assert secret not in ok.text
        assert secret not in caplog.text


def test_ask_rate_limit_and_daily_cap_against_postgres() -> None:
    admin_url = os.environ.get("TEST_DATABASE_URL_ADMIN")
    if not admin_url:
        pytest.skip("TEST_DATABASE_URL_ADMIN not set (run via Docker Postgres)")

    writer_url = admin_url.replace("postgres:postgres@", "app_writer:test_writer_pw_123@")
    with psycopg.connect(admin_url, autocommit=True) as conn:
        conn.execute("TRUNCATE TABLE app_ops.daily_usage, app_ops.rate_limits, app_ops.request_logs;")

    writer = AppWriterDB(writer_url, min_size=1, max_size=2)
    try:
        fake = FakeBoundLLM(
            [
                make_tool_call_msg("refuse", {"reason": "r1"}),
                make_tool_call_msg("refuse", {"reason": "r2"}),
                make_tool_call_msg("refuse", {"reason": "r3"}),
            ]
        )
        app = create_app(settings=_settings(rate_limit_per_ip_per_min=2), llm=fake, writer=writer)
        with TestClient(app) as client:
            assert client.post("/ask", json={"question": "q1"}).status_code == 200
            assert client.post("/ask", json={"question": "q2"}).status_code == 200
            third = client.post("/ask", json={"question": "q3"})
            assert third.status_code == 429
            assert third.json()["error"] == "rate_limit_exceeded"
            assert "Traceback" not in third.text
    finally:
        writer.close()


def test_ask_daily_spend_cap_returns_429() -> None:
    admin_url = os.environ.get("TEST_DATABASE_URL_ADMIN")
    if not admin_url:
        pytest.skip("TEST_DATABASE_URL_ADMIN not set (run via Docker Postgres)")

    writer_url = admin_url.replace("postgres:postgres@", "app_writer:test_writer_pw_123@")
    with psycopg.connect(admin_url, autocommit=True) as conn:
        conn.execute("TRUNCATE TABLE app_ops.daily_usage, app_ops.rate_limits, app_ops.request_logs;")
        conn.execute(
            "INSERT INTO app_ops.daily_usage (usage_date, request_count, estimated_spend_usd) "
            "VALUES (CURRENT_DATE, 1, 9.99);"
        )

    writer = AppWriterDB(writer_url, min_size=1, max_size=2)
    try:
        app = create_app(settings=_settings(daily_spend_cap_usd=5.0), llm=FakeBoundLLM([]), writer=writer)
        with TestClient(app) as client:
            r = client.post("/ask", json={"question": "hello"})
            assert r.status_code == 429
            assert r.json()["error"] == "daily_cap_exceeded"
    finally:
        writer.close()
