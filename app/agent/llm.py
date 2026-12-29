"""LLM factory (Anthropic Claude or Google Gemini), token extraction, and cost estimation.

CRITICAL (verified against official docs):
- Anthropic claude-sonnet-5-6: do NOT pass temperature, top_p, top_k, or forced tool_choice.
- Gemini (Google AI Studio): uses ChatGoogleGenerativeAI (langchain-google-genai >= 4.0)
  backed by the consolidated google-genai SDK.
- Always preserve signed reasoning/thinking blocks unmodified in LangGraph message history.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from app.config import Settings


@dataclass(frozen=True)
class TokenUsage:
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0

    def __add__(self, other: TokenUsage) -> TokenUsage:
        return TokenUsage(
            input_tokens=self.input_tokens + other.input_tokens,
            output_tokens=self.output_tokens + other.output_tokens,
            cache_read_tokens=self.cache_read_tokens + other.cache_read_tokens,
            cache_write_tokens=self.cache_write_tokens + other.cache_write_tokens,
        )


def create_chat_anthropic(settings: Settings) -> Any:
    """Instantiate ChatAnthropic with zero deprecated sampling parameters."""
    from langchain_anthropic import ChatAnthropic

    if not settings.anthropic_api_key:
        raise ValueError("ANTHROPIC_API_KEY is not configured.")

    return ChatAnthropic(
        model=settings.anthropic_model,
        api_key=settings.anthropic_api_key,
        max_tokens=settings.max_output_tokens,
        # Intentionally omitting temperature, top_p, top_k, and forced tool_choice.
    )


def create_chat_gemini(settings: Settings) -> Any:
    """Instantiate ChatGoogleGenerativeAI (Google AI Studio)."""
    from langchain_google_genai import ChatGoogleGenerativeAI

    if not settings.gemini_api_key:
        raise ValueError("GEMINI_API_KEY is not configured.")

    return ChatGoogleGenerativeAI(
        model=settings.gemini_model,
        google_api_key=settings.gemini_api_key,
        max_output_tokens=settings.max_output_tokens,
        max_retries=2,
        request_timeout=45,
    )


def create_llm(settings: Settings) -> Any:
    """Factory returning the configured provider's LangChain chat model."""
    if settings.llm_provider == "gemini":
        return create_chat_gemini(settings)
    return create_chat_anthropic(settings)


def extract_usage(message: Any) -> TokenUsage:
    """Extract token counts from a LangChain AIMessage (Anthropic, Gemini, or FakeBoundLLM)."""
    meta = getattr(message, "usage_metadata", None) or {}
    if not isinstance(meta, dict):
        return TokenUsage()

    input_tokens = int(meta.get("input_tokens", 0) or 0)
    output_tokens = int(meta.get("output_tokens", 0) or 0)
    details = meta.get("input_token_details") or {}
    cache_read = int(details.get("cache_read", 0) or 0) if isinstance(details, dict) else 0
    cache_write = int(details.get("cache_creation", 0) or 0) if isinstance(details, dict) else 0
    return TokenUsage(
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        cache_read_tokens=cache_read,
        cache_write_tokens=cache_write,
    )


def estimate_cost_usd(usage: TokenUsage, settings: Settings) -> float:
    """Estimate USD cost using token pricing configured in Settings."""
    cost = (
        (usage.input_tokens / 1_000_000.0) * settings.price_input_per_mtok
        + (usage.output_tokens / 1_000_000.0) * settings.price_output_per_mtok
        + (usage.cache_read_tokens / 1_000_000.0) * settings.price_cache_read_per_mtok
        + (usage.cache_write_tokens / 1_000_000.0) * settings.price_cache_write_per_mtok
    )
    return round(cost, 6)
