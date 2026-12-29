"""get_metric_definitions(terms) tool — semantic layer lookup (Configs C & D only)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import yaml
from langchain_core.tools import tool

DEFAULT_SEMANTIC_PATH = Path(__file__).resolve().parent.parent / "semantic" / "business.yaml"


def load_semantic_layer(path: Path = DEFAULT_SEMANTIC_PATH) -> dict[str, Any]:
    return yaml.safe_load(path.read_text(encoding="utf-8")) or {}


def lookup_terms(terms: list[str], semantic: dict[str, Any]) -> dict[str, Any]:
    metrics: dict[str, Any] = semantic.get("metrics", {})
    ambiguous: dict[str, Any] = semantic.get("ambiguous_terms", {})
    matched_metrics: dict[str, Any] = {}
    matched_ambiguous: dict[str, str] = {}
    unmatched: list[str] = []

    for term in terms:
        q = term.strip().lower()
        hit = False
        if q in {"coverage", "dates", "date_range", "months", "time"}:
            hit = True
        if q in {"join", "joins", "fan-out", "fanout", "traps"}:
            hit = True
        if q in {"typo", "typos", "lenght", "columns"}:
            hit = True

        for name, spec in metrics.items():
            aliases = [a.lower() for a in spec.get("aliases", [])]
            if q == name.lower() or q in aliases or name.lower() in q or any(a in q for a in aliases):
                matched_metrics[name] = spec
                hit = True

        for word, guidance in ambiguous.items():
            if q == word.lower() or word.lower() in q:
                matched_ambiguous[word] = guidance
                hit = True

        if not hit:
            unmatched.append(term)

    return {
        "ok": True,
        "data_coverage": semantic.get("data_coverage", {}),
        "metrics": matched_metrics or metrics,
        "ambiguous_terms": matched_ambiguous,
        "approved_joins": semantic.get("approved_joins", []),
        "known_column_typos": semantic.get("known_column_typos", []),
        "unmatched_terms": unmatched,
    }


def build_get_metric_definitions_tool(semantic_path: Path = DEFAULT_SEMANTIC_PATH):
    semantic = load_semantic_layer(semantic_path)

    @tool("get_metric_definitions")
    def get_metric_definitions(terms: list[str]) -> str:
        """Look up approved business metric formulas, join fan-out traps, coverage dates, and ambiguous words."""
        if not terms:
            return json.dumps(
                {
                    "ok": False,
                    "error_type": "empty_terms",
                    "message": "Provide at least one metric or business term.",
                    "hint": "Examples: ['revenue', 'unique customers', 'best', 'recent', 'joins'].",
                }
            )
        return json.dumps(lookup_terms(terms, semantic))

    return get_metric_definitions
