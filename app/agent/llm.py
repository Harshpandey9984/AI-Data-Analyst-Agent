"""LLM factory, token-usage extraction, and cost calculation.

CRITICAL (verified against Anthropic docs for claude-sonnet-5-6):
- Do NOT pass temperature, top_p, or top_k (returns HTTP 400 on Sonnet 5.6).
- Do NOT force tool_choice ('any' or named tool); keep default 'auto'.
- Preserve signed adaptive thinking blocks unmodified in LangGraph message history.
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


def extract_usage(message: Any) -> TokenUsage:
    """Extract token counts from a LangChain AIMessage or fake LLM message."""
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
    """Estimate USD cost using verified Anthropic token pricing from Settings."""
    cost = (
        (usage.input_tokens / 1_000_000.0) * settings.price_input_per_mtok
        + (usage.output_tokens / 1_000_000.0) * settings.price_output_per_mtok
        + (usage.cache_read_tokens / 1_000_000.0) * settings.price_cache_read_per_mtok
        + (usage.cache_write_tokens / 1_000_000.0) * settings.price_cache_write_per_mtok
    )
    return round(cost, 6)
