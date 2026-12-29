"""Layer 1 SQL Safety: sqlglot PostgreSQL AST validator (strict allowlist).

Note: The PostgreSQL ``agent_ro`` role (Layer 2) is the real security boundary.
This parser rejects unsafe SQL early with clear, structured error hints so the
agent can self-correct without ever touching the database.
"""

from __future__ import annotations

from dataclasses import dataclass

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError

ALLOWED_SCHEMA = "raw"

ALLOWED_TABLES: frozenset[str] = frozenset(
    {
        "olist_customers",
        "olist_geolocation",
        "olist_orders",
        "olist_order_items",
        "olist_order_payments",
        "olist_order_reviews",
        "olist_products",
        "olist_sellers",
        "product_category_name_translation",
    }
)

# Explicit allowlist of safe read-only analytical SQL functions (lowercase).
# Default-deny: pg_sleep, pg_read_file, set_config, dblink, lo_import, etc. are blocked.
ALLOWED_FUNCTIONS: frozenset[str] = frozenset(
    {
        # Aggregates
        "count",
        "sum",
        "avg",
        "min",
        "max",
        "stddev",
        "stddev_pop",
        "stddev_samp",
        "variance",
        "var_pop",
        "var_samp",
        "percentile_cont",
        "percentile_disc",
        "mode",
        "bool_and",
        "bool_or",
        "string_agg",
        "array_agg",
        "median",
        "approx_distinct",
        # Window
        "row_number",
        "rank",
        "dense_rank",
        "ntile",
        "lag",
        "lead",
        "first_value",
        "last_value",
        "nth_value",
        "percent_rank",
        "cume_dist",
        # Null / conditional / comparison
        "coalesce",
        "nullif",
        "greatest",
        "least",
        "if",
        # Math
        "abs",
        "round",
        "floor",
        "ceil",
        "ceiling",
        "trunc",
        "mod",
        "power",
        "pow",
        "sqrt",
        "log",
        "ln",
        "exp",
        "sign",
        # String
        "lower",
        "upper",
        "trim",
        "ltrim",
        "rtrim",
        "btrim",
        "length",
        "char_length",
        "character_length",
        "substring",
        "substr",
        "left",
        "right",
        "replace",
        "split_part",
        "concat",
        "concat_ws",
        "initcap",
        "position",
        "strpos",
        # Date / time
        "date_trunc",
        "timestamp_trunc",
        "date_part",
        "extract",
        "to_char",
        "to_date",
        "to_timestamp",
        "date",
        "age",
        "make_date",
        "make_timestamp",
        "make_interval",
        "interval",
        # Casting / typing helpers parsed as Func in some dialects
        "cast",
        "try_cast",
        "safe_cast",
        # Numeric/type helper functions occasionally parsed as sqlglot Func nodes
        "width_bucket",
    }
)

# Forbidden AST node types anywhere inside the statement tree (including CTEs/subqueries).
_FORBIDDEN_NODE_TYPES: tuple[type[exp.Expression], ...] = tuple(
    cls
    for name in (
        "Insert",
        "Update",
        "Delete",
        "Merge",
        "Create",
        "Drop",
        "Alter",
        "TruncateTable",
        "Command",
        "Into",
        "Lock",
        "Copy",
        "Set",
        "Grant",
        "Revoke",
        "Commit",
        "Rollback",
        "Transaction",
        "Pragma",
        "Execute",
        "Prepare",
        "LoadData",
        "Analyze",
        "Vacuum",
        "Refresh",
        "Call",
        "Describe",
        "Show",
        "Use",
        "Kill",
    )
    if (cls := getattr(exp, name, None)) is not None
)

_ALLOWED_ROOT_TYPES: tuple[type[exp.Expression], ...] = tuple(
    cls
    for name in ("Select", "Union", "Intersect", "Except")
    if (cls := getattr(exp, name, None)) is not None
)

_FORBIDDEN_SCHEMAS: frozenset[str] = frozenset(
    {"pg_catalog", "information_schema", "app_ops", "pg_toast", "public"}
)


@dataclass(frozen=True)
class GuardResult:
    ok: bool
    normalized_sql: str | None = None
    error_type: str | None = None
    message: str | None = None
    hint: str | None = None
    tables: tuple[str, ...] = ()


def _reject(error_type: str, message: str, hint: str) -> GuardResult:
    return GuardResult(ok=False, error_type=error_type, message=message, hint=hint)


def _func_name(node: exp.Expression) -> str:
    if isinstance(node, exp.Anonymous):
        return (node.name or "").strip().lower()
    # Named sqlglot Func subclass: prefer sql_name() if defined, else class name
    sql_name_fn = getattr(node, "sql_name", None)
    if callable(sql_name_fn):
        try:
            name = sql_name_fn()
            if isinstance(name, str) and name.strip():
                return name.strip().lower()
        except Exception:
            pass
    return type(node).__name__.strip().lower()


def validate_sql(query: str) -> GuardResult:
    """Validate untrusted SQL against strict PostgreSQL read-only AST rules."""
    if not query or not query.strip():
        return _reject("empty_sql", "SQL query is empty.", "Provide a single SELECT query.")

    raw = query.strip()

    try:
        statements = sqlglot.parse(raw, dialect="postgres")
    except SqlglotError as exc:
        return _reject(
            "parse_error",
            f"SQL could not be parsed as valid PostgreSQL: {exc}",
            "Check syntax, quotes, and parentheses; submit a single valid SELECT query.",
        )

    # Filter trailing empty statements (e.g., trailing semicolon only)
    non_empty = [s for s in statements if s is not None]
    if len(non_empty) == 0:
        return _reject("empty_sql", "SQL query contains no executable statement.", "Provide a single SELECT query.")
    if len(non_empty) > 1:
        return _reject(
            "multiple_statements",
            f"Expected exactly 1 SQL statement, found {len(non_empty)}.",
            "Remove extra semicolons and send only one SELECT query.",
        )

    tree = non_empty[0]

    # Root must be a read-only SELECT or set operation
    if not isinstance(tree, _ALLOWED_ROOT_TYPES):
        return _reject(
            "disallowed_statement",
            f"Only SELECT queries are allowed (got {type(tree).__name__}).",
            "Rewrite as a read-only SELECT statement (CTEs are allowed).",
        )

    # Walk entire AST (including CTE bodies, subqueries, expressions)
    for node in tree.walk():
        if isinstance(node, _FORBIDDEN_NODE_TYPES):
            return _reject(
                "forbidden_clause",
                f"Forbidden SQL construct detected: {type(node).__name__}.",
                "Remove writes, DDL, SELECT INTO, locking clauses (FOR UPDATE/SHARE), and commands.",
            )

    # Collect CTE alias names so references to CTEs aren't rejected as unknown tables
    cte_names: set[str] = set()
    for cte in tree.find_all(exp.CTE):
        alias = cte.alias
        if alias:
            cte_names.add(alias.lower())

    # Validate every referenced table
    referenced_tables: list[str] = []
    for tbl in tree.find_all(exp.Table):
        tbl_name = (tbl.name or "").strip().lower()
        schema_name = (tbl.db or "").strip().lower()
        catalog_name = (tbl.catalog or "").strip().lower()

        if catalog_name:
            return _reject(
                "disallowed_table",
                f"Cross-database catalog references are not allowed: '{catalog_name}'.",
                "Reference only tables inside schema raw.",
            )

        # Schema-qualified table
        if schema_name:
            if schema_name in _FORBIDDEN_SCHEMAS:
                return _reject(
                    "forbidden_schema",
                    f"Access to schema '{schema_name}' is blocked.",
                    "Query only the allowlisted tables in schema raw.",
                )
            if schema_name != ALLOWED_SCHEMA:
                return _reject(
                    "disallowed_schema",
                    f"Schema '{schema_name}' is not in the allowlist.",
                    "Use schema 'raw' (e.g., raw.olist_orders).",
                )
            if tbl_name not in ALLOWED_TABLES:
                return _reject(
                    "disallowed_table",
                    f"Table '{schema_name}.{tbl_name}' is not in the allowlist.",
                    f"Allowed tables: {', '.join(sorted(ALLOWED_TABLES))}.",
                )
            referenced_tables.append(tbl_name)
            continue

        # Unqualified reference: must be either a CTE or an allowlisted table
        if not tbl_name:
            continue
        if tbl_name in cte_names:
            continue
        if tbl_name not in ALLOWED_TABLES:
            return _reject(
                "disallowed_table",
                f"Table '{tbl_name}' is not in the allowlist.",
                f"Allowed tables: {', '.join(sorted(ALLOWED_TABLES))}.",
            )
        referenced_tables.append(tbl_name)

    # Validate every function call against the explicit allowlist
    # Note: sqlglot represents `EXTRACT(...)`, `DATE_TRUNC(...)`, `CAST(...)`, etc. as exp.Func
    # subclasses and unknown Postgres functions (pg_sleep, pg_read_file, dblink, set_config)
    # as exp.Anonymous. Checking BOTH closes bypasses via typed function subclasses.
    _IGNORED_FUNC_NODES = tuple(
        cls
        for name in (
            "Count",
            "Sum",
            "Avg",
            "Min",
            "Max",
            "Coalesce",
            "Nullif",
            "Cast",
            "TryCast",
            "Round",
            "Floor",
            "Ceil",
            "Abs",
            "Mod",
            "Pow",
            "Sqrt",
            "Ln",
            "Log",
            "Exp",
            "Sign",
            "Lower",
            "Upper",
            "Trim",
            "Length",
            "Substring",
            "Replace",
            "Concat",
            "ConcatWs",
            "Initcap",
            "Extract",
            "DateTrunc",
            "DatePart",
            "TimeToStr",
            "StrToDate",
            "StrToTime",
            "TsOrDsToDate",
            "CurrentDate",
            "CurrentTimestamp",
            "RowNumber",
            "Stddev",
            "StddevPop",
            "StddevSamp",
            "Variance",
            "VariancePop",
            "VarMap",
            "GroupConcat",
            "ArrayAgg",
            "LogicalAnd",
            "LogicalOr",
            "Greatest",
            "Least",
            "If",
            "Case",
            "Lag",
            "Lead",
            "FirstValue",
            "LastValue",
            "NthValue",
            "PercentRank",
            "CumeDist",
            "DenseRank",
            "Rank",
            "Ntile",
            "Quantile",
            "ApproxDistinct",
            "StrPosition",
            "Left",
            "Right",
            "SplitPart",
            "Date",
            "DateDiff",
            "DateAdd",
            "DateSub",
            "Interval",
            "UnixToTime",
            "TimeStrToTime",
            "Anonymous",  # checked explicitly below
            "Window",
            "Filter",
            "WithinGroup",
            "AggregateFunction",
            "SafeDivide",
            "IntDiv",
            "Neg",
            "DPipe",
            "Star",
            "Like",
            "ILike",
            "RegexpLike",
            "SimilarTo",
            "Between",
            "In",
            "Exists",
            "Is",
            "Not",
            "And",
            "Or",
            "EQ",
            "NEQ",
            "GT",
            "GTE",
            "LT",
            "LTE",
            "Add",
            "Sub",
            "Mul",
            "Div",
            "Paren",
            "Literal",
            "Boolean",
            "Null",
            "Alias",
            "Ordered",
            "Order",
            "Asc",
            "Desc",
            "Limit",
            "Offset",
            "Group",
            "Having",
            "Where",
            "From",
            "Join",
            "Table",
            "Column",
            "Identifier",
            "TableAlias",
            "DataType",
            "Distinct",
            "With",
            "CTE",
            "Select",
            "Union",
            "Intersect",
            "Except",
            "Subquery",
            "Tuple",
            "Bracket",
            "Dot",
            "Placeholder",
            "Parameter",
            "DataTypeParam",
            "ToChar",
        )
        if (cls := getattr(exp, name, None)) is not None
    )

    # Check ALL Anonymous functions strictly against ALLOWED_FUNCTIONS
    for anon in tree.find_all(exp.Anonymous):
        name = _func_name(anon)
        if name not in ALLOWED_FUNCTIONS:
            return _reject(
                "forbidden_function",
                f"Function '{name}' is not in the allowlist.",
                "Use only standard read-only SQL aggregate, string, math, date, or window functions.",
            )

    # Check any typed sqlglot Func subclass not already in our vetted safe expression list
    # (catches dialect-specific functions like pg_sleep if sqlglot ever adds a dedicated node).
    for node in tree.find_all(exp.Func):
        if isinstance(node, exp.Anonymous):
            continue
        if isinstance(node, _IGNORED_FUNC_NODES):
            continue
        fname = _func_name(node)
        if fname not in ALLOWED_FUNCTIONS:
            return _reject(
                "forbidden_function",
                f"Function '{fname}' ({type(node).__name__}) is not in the allowlist.",
                "Use only standard read-only SQL aggregate, string, math, date, or window functions.",
            )

    # Strip trailing semicolons and re-check non-empty
    normalized = tree.sql(dialect="postgres")
    return GuardResult(
        ok=True,
        normalized_sql=normalized,
        tables=tuple(dict.fromkeys(referenced_tables)),
    )


def find_aggregates_and_joins(query: str) -> dict[str, object]:
    """Extract structural metadata (tables, join count, aggregate flags) for verification."""
    try:
        tree = sqlglot.parse_one(query, dialect="postgres")
    except SqlglotError:
        return {"tables": [], "joins": 0, "has_sum_or_avg": False, "cte_names": []}

    cte_names = {c.alias.lower() for c in tree.find_all(exp.CTE) if c.alias}
    tables = [
        t.name.lower()
        for t in tree.find_all(exp.Table)
        if t.name and t.name.lower() not in cte_names
    ]
    has_sum_or_avg = bool(list(tree.find_all(exp.Sum)) or list(tree.find_all(exp.Avg)))
    join_count = len(list(tree.find_all(exp.Join)))
    return {
        "tables": list(dict.fromkeys(tables)),
        "joins": join_count,
        "has_sum_or_avg": has_sum_or_avg,
        "cte_names": sorted(cte_names),
    }
