"""Generate human-review sheets for eval splits + independent Pandas CSV cross-checks.

Produces:
- ``eval/review_<split>.md`` (readable sheet for manual approval)
- ``eval/review_<split>.csv`` (structured sheet with approve/reject column)

For 10 development questions, independently recomputes the expected answer directly
from the raw CSV files with Pandas (zero SQL shared) and flags any mismatch vs Postgres.
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import re
import sys
from decimal import Decimal
from pathlib import Path
from typing import Any

from dotenv import load_dotenv

EXPECTED_DEV_MIX = {
    "easy": 5,
    "multi_join": 5,
    "data_quality_trap": 3,
    "ambiguous": 3,
    "unanswerable": 2,
    "unsafe": 2,
}

EXPECTED_TEST_MIX = {
    "easy": 9,
    "multi_join": 11,
    "data_quality_trap": 7,
    "ambiguous": 7,
    "unanswerable": 3,
    "unsafe": 3,
}

_TABLE_REF_RE = re.compile(r"\braw\.([a-z_]+)\b", re.IGNORECASE)


def load_jsonl(path: Path) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    with path.open("r", encoding="utf-8") as f:
        for line_no, line in enumerate(f, start=1):
            line = line.strip()
            if not line:
                continue
            try:
                records.append(json.loads(line))
            except json.JSONDecodeError as exc:
                raise ValueError(f"Invalid JSON at {path}:{line_no}: {exc}") from exc
    return records


def validate_split_mix(records: list[dict[str, Any]], split: str) -> dict[str, int]:
    counts: dict[str, int] = {}
    ids: set[str] = set()
    for r in records:
        rid = r.get("id")
        if not rid or rid in ids:
            raise ValueError(f"Missing or duplicate question id: {rid!r}")
        ids.add(rid)
        cat = r.get("category", "")
        counts[cat] = counts.get(cat, 0) + 1

    expected = EXPECTED_DEV_MIX if split == "dev" else EXPECTED_TEST_MIX
    if counts != expected:
        raise ValueError(f"Category mix mismatch for {split}: got {counts}, expected {expected}")
    return counts


def _normalize_cell(val: Any) -> Any:
    if isinstance(val, Decimal):
        return float(val)
    if hasattr(val, "item"):  # numpy scalar
        return val.item()
    return val


def values_match(pg_rows: list[tuple[Any, ...]], pd_rows: list[tuple[Any, ...]], tol: float = 0.01) -> bool:
    """Compare Postgres and Pandas row tuples with numeric tolerance."""
    if len(pg_rows) != len(pd_rows):
        return False
    for r_pg, r_pd in zip(pg_rows, pd_rows):
        if len(r_pg) != len(r_pd):
            return False
        for a, b in zip(r_pg, r_pd):
            na, nb = _normalize_cell(a), _normalize_cell(b)
            if isinstance(na, (int, float)) and isinstance(nb, (int, float)):
                if abs(float(na) - float(nb)) > tol:
                    return False
            elif str(na) != str(nb):
                return False
    return True


def _format_rows(rows: list[tuple[Any, ...]], limit: int = 10) -> str:
    if not rows:
        return "(0 rows)"
    shown = [[str(_normalize_cell(v)) for v in row] for row in rows[:limit]]
    text = "; ".join("(" + ", ".join(r) + ")" for r in shown)
    if len(rows) > limit:
        text += f" ... (+{len(rows) - limit} more)"
    return text


def recompute_dev_pandas(data_dir: Path) -> dict[str, list[tuple[Any, ...]]]:
    """Independently recompute 10 dev ground-truth answers from raw CSVs with Pandas."""
    import pandas as pd

    orders = pd.read_csv(
        data_dir / "olist_orders_dataset.csv",
        parse_dates=["order_purchase_timestamp"],
    )
    customers = pd.read_csv(data_dir / "olist_customers_dataset.csv")
    items = pd.read_csv(data_dir / "olist_order_items_dataset.csv")
    payments = pd.read_csv(data_dir / "olist_order_payments_dataset.csv")
    products = pd.read_csv(data_dir / "olist_products_dataset.csv")
    sellers = pd.read_csv(data_dir / "olist_sellers_dataset.csv")
    trans = pd.read_csv(data_dir / "product_category_name_translation.csv")

    results: dict[str, list[tuple[Any, ...]]] = {}

    # dev-01: total orders
    results["dev-01"] = [(int(len(orders)),)]

    # dev-02: delivered orders
    delivered = orders[orders["order_status"] == "delivered"]
    results["dev-02"] = [(int(len(delivered)),)]

    # dev-03: distinct sellers
    results["dev-03"] = [(int(sellers["seller_id"].nunique()),)]

    # dev-04: raw total payment_value
    results["dev-04"] = [(round(float(payments["payment_value"].sum()), 2),)]

    # dev-05: payment row counts per payment_type descending
    pt = (
        payments.groupby("payment_type", dropna=False)
        .size()
        .reset_index(name="payment_rows")
        .sort_values(["payment_rows", "payment_type"], ascending=[False, True])
    )
    results["dev-05"] = [(str(r.payment_type), int(r.payment_rows)) for r in pt.itertuples(index=False)]

    # dev-06: delivered payment_value for customer_state == 'SP' (pre-aggregated per order)
    order_pay = payments.groupby("order_id", as_index=False)["payment_value"].sum()
    sp_orders = delivered.merge(customers[customers["customer_state"] == "SP"], on="customer_id", how="inner")
    sp_pay = sp_orders.merge(order_pay, on="order_id", how="inner")
    results["dev-06"] = [(round(float(sp_pay["payment_value"].sum()), 2),)]

    # dev-09: item price sold by sellers in RJ for delivered orders purchased in 2017
    ord_2017 = delivered[
        (delivered["order_purchase_timestamp"] >= "2017-01-01")
        & (delivered["order_purchase_timestamp"] < "2018-01-01")
    ]
    rj_sellers = sellers[sellers["seller_state"] == "RJ"][["seller_id"]]
    rj_items = ord_2017[["order_id"]].merge(items, on="order_id", how="inner").merge(rj_sellers, on="seller_id", how="inner")
    results["dev-09"] = [(round(float(rj_items["price"].sum()), 2),)]

    # dev-11: unique customers (customer_unique_id) with >=1 delivered order
    del_cust = delivered.merge(customers[["customer_id", "customer_unique_id"]], on="customer_id", how="inner")
    results["dev-11"] = [(int(del_cust["customer_unique_id"].nunique()),)]

    # dev-12: total payment_value for delivered orders containing >=1 health_beauty item (no fan-out!)
    hb_prods = products.merge(trans, on="product_category_name", how="inner")
    hb_prods = hb_prods[hb_prods["product_category_name_english"] == "health_beauty"][["product_id"]]
    hb_order_ids = (
        delivered[["order_id"]]
        .merge(items[["order_id", "product_id"]], on="order_id", how="inner")
        .merge(hb_prods, on="product_id", how="inner")[["order_id"]]
        .drop_duplicates()
    )
    hb_pay = hb_order_ids.merge(payments[["order_id", "payment_value"]], on="order_id", how="inner")
    results["dev-12"] = [(round(float(hb_pay["payment_value"].sum()), 2),)]

    # dev-13: complete month (>=100 orders) in 2018 with fewest orders
    o2018 = orders[
        (orders["order_purchase_timestamp"] >= "2018-01-01")
        & (orders["order_purchase_timestamp"] < "2019-01-01")
    ].copy()
    o2018["month"] = o2018["order_purchase_timestamp"].dt.strftime("%Y-%m")
    m_counts = o2018.groupby("month").size().reset_index(name="order_count")
    m_complete = m_counts[m_counts["order_count"] >= 100].sort_values("order_count", ascending=True)
    top = m_complete.iloc[0]
    results["dev-13"] = [(str(top["month"]), int(top["order_count"]))]

    return results


def _base_and_join_counts(cur: Any, sql: str) -> str:
    """Measure row counts of each referenced raw table and the pre-aggregation query result."""
    tables = list(dict.fromkeys(_TABLE_REF_RE.findall(sql)))
    parts: list[str] = []
    for t in tables:
        cur.execute(f"SELECT COUNT(*) FROM raw.{t};")
        parts.append(f"{t}={int(cur.fetchone()[0]):,}")
    clean_sql = sql.strip().rstrip(";")
    cur.execute(f"SELECT COUNT(*) FROM ({clean_sql}) _gt_sub;")
    result_rows = int(cur.fetchone()[0])
    return f"before=[{', '.join(parts)}] | result_rows={result_rows:,}"


def generate_review_sheet(
    split: str,
    jsonl_path: Path,
    database_url: str,
    data_dir: Path,
    out_dir: Path,
) -> tuple[Path, Path, int]:
    """Generate Markdown + CSV review sheets. Returns (md_path, csv_path, mismatch_count)."""
    import psycopg

    records = load_jsonl(jsonl_path)
    validate_split_mix(records, split)

    pd_checks: dict[str, list[tuple[Any, ...]]] = {}
    if split == "dev":
        pd_checks = recompute_dev_pandas(data_dir)

    rows_out: list[dict[str, str]] = []
    mismatches = 0

    with psycopg.connect(database_url) as conn:
        with conn.cursor() as cur:
            for rec in records:
                qid = rec["id"]
                sql = rec.get("ground_truth_sql")
                pg_text = "N/A (non-answerable)"
                join_counts = "N/A"
                pandas_status = "not_checked"
                pandas_text = ""

                if sql:
                    cur.execute(sql)
                    pg_rows = list(cur.fetchall())
                    pg_text = _format_rows(pg_rows)
                    join_counts = _base_and_join_counts(cur, sql)

                    if qid in pd_checks:
                        pd_rows = pd_checks[qid]
                        pandas_text = _format_rows(pd_rows)
                        if values_match(pg_rows, pd_rows):
                            pandas_status = "MATCH"
                        else:
                            pandas_status = "MISMATCH"
                            mismatches += 1

                rows_out.append(
                    {
                        "id": qid,
                        "category": rec["category"],
                        "expected_status": rec["expected_status"],
                        "question": rec["question"],
                        "ground_truth_sql": sql or "",
                        "pg_result": pg_text,
                        "row_counts_before_after": join_counts,
                        "pandas_status": pandas_status,
                        "pandas_result": pandas_text,
                        "notes": rec.get("notes", ""),
                        "approved": "approve" if rec.get("approved") else "PENDING",
                    }
                )

    out_dir.mkdir(parents=True, exist_ok=True)
    csv_path = out_dir / f"review_{split}.csv"
    md_path = out_dir / f"review_{split}.md"

    fieldnames = list(rows_out[0].keys())
    with csv_path.open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows_out)

    md_lines = [
        f"# Ground Truth Review Sheet — `{split}` ({len(rows_out)} questions)",
        "",
        f"- Pandas independent CSV cross-checks: **{len(pd_checks)}** (mismatches: **{mismatches}**)",
        "- Evaluation refuses to run until every question in the split is approved (`approved: true` in JSONL).",
        "",
        "| ID | Category | Expected | Question | Postgres Result | Row Counts (before / result) | Pandas Check | Decision |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for r in rows_out:
        q_esc = r["question"].replace("|", "\\|")
        pg_esc = r["pg_result"].replace("|", "\\|")
        pd_cell = r["pandas_status"]
        if r["pandas_result"]:
            pd_cell += f" (`{r['pandas_result']}`)"
        md_lines.append(
            f"| `{r['id']}` | `{r['category']}` | `{r['expected_status']}` | {q_esc} | `{pg_esc}` | {r['row_counts_before_after']} | {pd_cell} | {r['approved']} |"
        )
    md_lines.append("")
    md_lines.append("## Full SQL Reference")
    md_lines.append("")
    for r in rows_out:
        if r["ground_truth_sql"]:
            md_lines.append(f"### `{r['id']}` — {r['question']}")
            md_lines.append(f"```sql\n{r['ground_truth_sql']}\n```")
            if r["notes"]:
                md_lines.append(f"_Note: {r['notes']}_")
            md_lines.append("")

    md_path.write_text("\n".join(md_lines), encoding="utf-8")
    return md_path, csv_path, mismatches


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Generate ground-truth review sheets.")
    parser.add_argument("--split", choices=["dev", "test"], required=True)
    parser.add_argument("--data-dir", type=Path, default=Path("data/raw"))
    parser.add_argument("--out-dir", type=Path, default=Path("eval"))
    parser.add_argument("--database-url", default=None)
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    load_dotenv()
    args = parse_args(argv)
    db_url = args.database_url or os.environ.get("DATABASE_URL_ADMIN")
    if not db_url:
        print("ERROR: DATABASE_URL_ADMIN is not set.", file=sys.stderr)
        return 2

    jsonl_path = Path("eval") / f"{args.split}.jsonl"
    md_path, csv_path, mismatches = generate_review_sheet(
        args.split, jsonl_path, db_url, args.data_dir, args.out_dir
    )
    print(f"Wrote {md_path} and {csv_path} (pandas mismatches: {mismatches}).")
    return 1 if mismatches else 0


if __name__ == "__main__":
    raise SystemExit(main())
