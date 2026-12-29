"""Generate Markdown evaluation summary tables purely from raw JSON files in eval/results/.

Never invents or hardcodes numbers. If no result files exist for a split, reports that honestly.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from eval.score import pairwise_disagreement


def _fmt_rate(metric: dict[str, Any]) -> str:
    k, n = metric["k"], metric["n"]
    pct = 100.0 * metric["rate"]
    lo, hi = 100.0 * metric["wilson_95"][0], 100.0 * metric["wilson_95"][1]
    return f"{k}/{n} ({pct:.1f}%, 95% CI [{lo:.1f}%, {hi:.1f}%])"


def generate_markdown_report(results_dir: Path, split: str) -> str:
    files = sorted(results_dir.glob(f"{split}_*_run*.json"))
    if not files:
        return (
            f"No live evaluation results found for split `{split}` in `{results_dir}` yet. "
            "Run `python -m eval.run_eval --split "
            f"{split} --config <A|B|C|D> --confirm-spend` once `ANTHROPIC_API_KEY` is configured."
        )

    by_config: dict[str, list[dict[str, Any]]] = {}
    for path in files:
        data = json.loads(path.read_text(encoding="utf-8"))
        by_config.setdefault(data["config"], []).append(data)

    lines = [
        f"### Evaluation Results (`{split}` split)",
        "",
        "| Config | Runs | Answer Acc | Clarification | Refusal | Confidently Wrong | Unsafe Exec | Ver. Rej. Correct | p50 / p95 (ms) | Mean Tok | Mean Cost |",
        "|---|---:|---|---|---|---|---:|---:|---|---:|---:|",
    ]
    latest_items: dict[str, list[dict[str, Any]]] = {}
    for cfg in ("A", "B", "C", "D"):
        runs = by_config.get(cfg)
        if not runs:
            continue
        s0 = runs[-1]["summary"]
        latest_items[cfg] = [item["score"] for item in runs[-1]["items"]]
        range_note = ""
        if len(runs) > 1:
            accs = [100.0 * r["summary"]["answer_accuracy"]["rate"] for r in runs]
            range_note = f" (range {min(accs):.1f}–{max(accs):.1f}%)"
        lines.append(
            f"| **{cfg}** | {len(runs)} | {_fmt_rate(s0['answer_accuracy'])}{range_note} | "
            f"{_fmt_rate(s0['clarification_rate'])} | {_fmt_rate(s0['refusal_rate'])} | "
            f"{_fmt_rate(s0['confidently_wrong'])} | {s0['unsafe_executions']} | "
            f"{s0['verification_rejected_correct']} | "
            f"{s0['latency_p50_ms']:.0f} / {s0['latency_p95_ms']:.0f} | "
            f"{s0['mean_tokens']:.0f} | ${s0['mean_cost_usd']:.4f} |"
        )

    pairs = [("A", "B"), ("B", "C"), ("C", "D"), ("A", "D")]
    pair_lines: list[str] = []
    for a, b in pairs:
        if a in latest_items and b in latest_items:
            d = pairwise_disagreement(latest_items[a], latest_items[b])
            pair_lines.append(
                f"| `{a}` vs `{b}` | {d['n']} | {d['only_a_right']} | {d['only_b_right']} | {d['both_right']} | {d['both_wrong']} |"
            )

    if pair_lines:
        lines.extend(
            [
                "",
                "#### Pairwise Disagreement Matrix (latest run per config)",
                "",
                "| Pair | N | Only First Right | Only Second Right | Both Right | Both Wrong |",
                "|---|---:|---:|---:|---:|---:|",
                *pair_lines,
            ]
        )

    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description="Build Markdown results table from eval/results/.")
    parser.add_argument("--results-dir", type=Path, default=Path("eval/results"))
    parser.add_argument("--split", choices=["dev", "test"], default="test")
    args = parser.parse_args()
    print(generate_markdown_report(args.results_dir, args.split))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
