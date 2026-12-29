"""Application settings loaded from environment variables."""

from __future__ import annotations

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # Anthropic Claude API (do NOT set temperature or force tool_choice on Sonnet 5.6)
    anthropic_api_key: str = Field(default="", alias="ANTHROPIC_API_KEY")
    anthropic_model: str = Field(default="claude-sonnet-5-6", alias="ANTHROPIC_MODEL")
    max_output_tokens: int = Field(default=4096, alias="MAX_OUTPUT_TOKENS", ge=256, le=32768)

    # Verified Anthropic claude-sonnet-5-6 pricing (USD per 1M tokens)
    price_input_per_mtok: float = Field(default=2.00, alias="PRICE_INPUT_PER_MTOK", ge=0)
    price_output_per_mtok: float = Field(default=10.00, alias="PRICE_OUTPUT_PER_MTOK", ge=0)
    price_cache_read_per_mtok: float = Field(default=0.10, alias="PRICE_CACHE_READ_PER_MTOK", ge=0)
    price_cache_write_per_mtok: float = Field(default=2.50, alias="PRICE_CACHE_WRITE_PER_MTOK", ge=0)

    # PostgreSQL 16 URLs (separate least-privilege roles)
    database_url_ro: str = Field(default="", alias="DATABASE_URL_RO")
    database_url_admin: str = Field(default="", alias="DATABASE_URL_ADMIN")
    database_url_writer: str = Field(default="", alias="DATABASE_URL_WRITER")

    # Runtime limits
    max_result_rows: int = Field(default=50, alias="MAX_RESULT_ROWS", ge=1, le=500)
    max_analysis_rows: int = Field(default=5000, alias="MAX_ANALYSIS_ROWS", ge=10, le=50000)
    max_steps: int = Field(default=10, alias="MAX_STEPS", ge=1, le=25)
    query_timeout_ms: int = Field(default=10000, alias="QUERY_TIMEOUT_MS", ge=100, le=60000)
    db_pool_min: int = Field(default=1, alias="DB_POOL_MIN", ge=1, le=10)
    db_pool_max: int = Field(default=5, alias="DB_POOL_MAX", ge=1, le=20)

    # Public demo limits
    rate_limit_per_ip_per_min: int = Field(default=10, alias="RATE_LIMIT_PER_IP_PER_MIN", ge=1)
    daily_request_cap: int = Field(default=200, alias="DAILY_REQUEST_CAP", ge=1)
    daily_spend_cap_usd: float = Field(default=5.00, alias="DAILY_SPEND_CAP_USD", ge=0.0)


def get_settings() -> Settings:
    return Settings()
