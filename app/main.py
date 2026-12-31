"""FastAPI application: GET /health, POST /ask, GET /.

Protects public demos with:
- strict Pydantic input caps (500 chars per field)
- DB-backed per-IP rate limiting (app_writer role; agent_ro cannot touch app_ops)
- DB-backed daily request and estimated spend caps
- one structured JSON log line per request (never logs API keys or secrets)
- clean error responses with zero stack traces
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import logging
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse

from app.agent.graph import run_agent
from app.agent.llm import create_llm
from app.config import Settings, get_settings
from app.db.connection import AppWriterDB, ReadOnlyDB
from app.schemas import AskRequest, AskResponse

logger = logging.getLogger("reliable_data_agent")
if not logger.handlers:
    handler = logging.StreamHandler()
    handler.setFormatter(logging.Formatter("%(message)s"))
    logger.addHandler(handler)
logger.setLevel(logging.INFO)

STATIC_INDEX = Path(__file__).resolve().parent / "static" / "index.html"


def _hash_ip(ip: str) -> str:
    return hashlib.sha256(ip.encode("utf-8")).hexdigest()[:24]


def _emit_json_log(resp: AskResponse, errors: list[str] | None = None) -> None:
    record = {
        "run_id": resp.run_id,
        "config": resp.config,
        "model": resp.model,
        "tool_calls": [{"tool": t.tool, "status": t.status, "summary": t.summary} for t in resp.trace],
        "errors": errors or [],
        "warnings": resp.warnings,
        "status": resp.status,
        "evidence_level": resp.evidence_level,
        "steps": resp.steps,
        "latency_ms": resp.latency_ms,
        "input_tokens": resp.input_tokens,
        "output_tokens": resp.output_tokens,
        "cache_read_tokens": resp.cache_read_tokens,
        "cache_write_tokens": resp.cache_write_tokens,
        "estimated_cost_usd": resp.estimated_cost_usd,
    }
    # Explicitly never logs ANTHROPIC_API_KEY, DATABASE_URL_*, or user IP raw address.
    logger.info(json.dumps(record))


def create_app(
    *,
    settings: Settings | None = None,
    llm: Any | None = None,
    db: ReadOnlyDB | None = None,
    writer: AppWriterDB | None = None,
) -> FastAPI:
    cfg = settings or get_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        owns_db = False
        owns_writer = False
        if db is None and cfg.database_url_ro:
            app.state.db = ReadOnlyDB(
                cfg.database_url_ro,
                min_size=cfg.db_pool_min,
                max_size=cfg.db_pool_max,
                timeout_ms=cfg.query_timeout_ms,
            )
            owns_db = True
        else:
            app.state.db = db

        if writer is None and cfg.database_url_writer:
            app.state.writer = AppWriterDB(cfg.database_url_writer, min_size=1, max_size=4)
            owns_writer = True
        else:
            app.state.writer = writer

        app.state.settings = cfg
        app.state.llm = llm
        yield

        if owns_db and app.state.db is not None:
            app.state.db.close()
        if owns_writer and app.state.writer is not None:
            app.state.writer.close()

    app = FastAPI(title="Reliable Data Analyst Agent", version="0.1.0", lifespan=lifespan)

    @app.exception_handler(Exception)
    async def _clean_error_handler(request: Request, exc: Exception) -> JSONResponse:
        # Never expose tracebacks, secrets, or internal connection strings.
        logger.error(json.dumps({"event": "unhandled_error", "error_type": type(exc).__name__}))
        return JSONResponse(
            status_code=500,
            content={"error": "internal_error", "message": "An unexpected error occurred. Please try again."},
        )

    @app.get("/health")
    @app.get("/api/status")
    def health() -> dict[str, Any]:
        return {
            "status": "ok",
            "provider": app.state.settings.llm_provider,
            "model": app.state.settings.active_model,
            "db_configured": app.state.db is not None,
        }

    @app.get("/")
    def index() -> FileResponse:
        return FileResponse(STATIC_INDEX, media_type="text/html; charset=utf-8")

    @app.post("/ask", response_model=AskResponse)
    def ask(body: AskRequest, request: Request) -> Any:
        s: Settings = app.state.settings
        active_writer: AppWriterDB | None = app.state.writer
        active_db: ReadOnlyDB | None = app.state.db

        now_utc = dt.datetime.now(dt.UTC).replace(tzinfo=None)
        window_start = now_utc.replace(second=0, microsecond=0)
        today = now_utc.date()
        client_ip = (request.client.host if request.client else "unknown")

        if active_writer is not None:
            allowed_ip = active_writer.check_and_increment_rate_limit(
                _hash_ip(client_ip),
                window_start,
                limit=s.rate_limit_per_ip_per_min,
            )
            if not allowed_ip:
                return JSONResponse(
                    status_code=429,
                    content={
                        "error": "rate_limit_exceeded",
                        "message": f"Rate limit exceeded ({s.rate_limit_per_ip_per_min} requests/minute).",
                    },
                )
            allowed_daily, reason = active_writer.check_daily_caps(
                today,
                request_cap=s.daily_request_cap,
                spend_cap_usd=s.daily_spend_cap_usd,
            )
            if not allowed_daily:
                return JSONResponse(
                    status_code=429,
                    content={"error": "daily_cap_exceeded", "message": reason or "Daily cap reached."},
                )

        active_llm = app.state.llm
        if active_llm is None:
            if not s.has_active_api_key:
                key_name = "GEMINI_API_KEY" if s.llm_provider == "gemini" else "ANTHROPIC_API_KEY"
                return JSONResponse(
                    status_code=503,
                    content={"error": "llm_unconfigured", "message": f"{key_name} is not configured on this server."},
                )
            active_llm = create_llm(s)

        resp = run_agent(
            body.question,
            llm=active_llm,
            settings=s,
            db=active_db,
            config="D",
            original_question=body.original_question,
            clarification=body.clarification,
        )

        err_list = [resp.failure_reason] if resp.failure_reason else []
        _emit_json_log(resp, errors=err_list)

        if active_writer is not None:
            try:
                active_writer.record_usage_and_log(
                    usage_date=today,
                    run_id=resp.run_id,
                    config=resp.config,
                    model=resp.model,
                    status=resp.status,
                    steps=resp.steps,
                    latency_ms=resp.latency_ms,
                    input_tokens=resp.input_tokens,
                    output_tokens=resp.output_tokens,
                    cache_read_tokens=resp.cache_read_tokens,
                    cache_write_tokens=resp.cache_write_tokens,
                    estimated_cost_usd=resp.estimated_cost_usd,
                    warnings_json=json.dumps(resp.warnings),
                    errors_json=json.dumps(err_list),
                    tool_calls_json=json.dumps([t.model_dump() for t in resp.trace]),
                )
            except Exception as exc:
                logger.error(json.dumps({"event": "usage_log_failed", "error_type": type(exc).__name__}))

        return resp

    return app


app = create_app()
