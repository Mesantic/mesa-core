# ------------------------------------------------------------------------
# mesa-core (c) 2026 Mesantic LLC. MIT License (see LICENSE).
# ------------------------------------------------------------------------
"""badkeys.py — the appendix section 3.6 mutations, per warehouse dialect.

The equivalence gate's `compare` only sees clean data, where every anchor has
children. That hides a whole class of rewrite bug: a COALESCE that moved from
the CTE to the terminal select returns 0 instead of NULL for an anchor with no
children, and compares equal. The Z1 review found five metrics with exactly
that defect and the clean-data gate had passed all of them.

This module holds the mutation statements and the row-multiset comparison, so
each zoo's `tools/v2_gate.py badkeys` is a thin wrapper rather than a fourth
copy of the same logic. Pure SQL strings and pure functions — no connection is
opened here.

The mutations are the same six ideas in every dialect:

  1. an order whose customer key is NULL
  2. an order whose customer key points at no customer (orphan)
  3. customers with no orders at all
  4. orders with no line items
  5. parts with no line items
  6. suppliers with no line items

Only the table reference and the modulo syntax differ. Redshift and T-SQL have
no `%` on every type, so the modulo is written as `MOD(a, b)`, which all four
engines accept.
"""
from __future__ import annotations

from dataclasses import dataclass

__all__ = [
    "Dialect",
    "DUCKDB",
    "BIGQUERY",
    "SNOWFLAKE",
    "REDSHIFT",
    "mutations",
    "row_multiset_sql",
    "compare_multisets",
]


@dataclass(frozen=True)
class Dialect:
    """How one warehouse spells the six mutations and a row multiset.

    ``orders``/``lineitem`` are the fully-qualified source table names, because
    every zoo points at a different place: DuckDB ``tpch_sf001.orders``,
    BigQuery ``tpch.orders``, Snowflake ``SNOWFLAKE_SAMPLE_DATA.TPCH_SF1.ORDERS``,
    Redshift a seeded ``orders`` table.
    """
    name: str
    orders: str
    lineitem: str
    #: How to write a float so two builds round the same way.
    round_expr: str = "ROUND({col}, 6)"
    #: Statement separator the client needs (BigQuery wants one per call).
    one_statement_per_call: bool = False


DUCKDB = Dialect("duckdb", "tpch_sf001.orders", "tpch_sf001.lineitem")
BIGQUERY = Dialect("bigquery", "tpch.orders", "tpch.lineitem",
                   one_statement_per_call=True)
SNOWFLAKE = Dialect("snowflake", "SNOWFLAKE_SAMPLE_DATA.TPCH_SF1.ORDERS",
                    "SNOWFLAKE_SAMPLE_DATA.TPCH_SF1.LINEITEM")
REDSHIFT = Dialect("redshift", "orders", "lineitem")


def mutations(d: Dialect) -> list[str]:
    """The six statements, in order. Run them all against a scratch copy.

    Every one is idempotent enough to run twice: the modulo predicates select
    the same rows, and setting a key to NULL twice is the same as once.
    """
    o, l = d.orders, d.lineitem
    return [
        f"UPDATE {o} SET o_custkey = NULL WHERE MOD(o_orderkey, 1500) = 0",
        f"UPDATE {o} SET o_custkey = 999999999 WHERE MOD(o_orderkey, 1500) = 1",
        f"UPDATE {o} SET o_custkey = NULL WHERE MOD(o_custkey, 100) = 0",
        f"DELETE FROM {l} WHERE MOD(l_orderkey, 1000) = 2",
        f"DELETE FROM {l} WHERE MOD(l_partkey, 200) = 0",
        f"DELETE FROM {l} WHERE l_suppkey IN (1, 2, 3)",
    ]


def row_multiset_sql(d: Dialect, table: str, columns: list[tuple[str, str]]) -> str:
    """A SELECT whose rows can be counted as a multiset.

    Every column is cast to text so a struct/object column compares by value
    rather than by Python type, and floats are rounded first — an AVG over a
    different row order can differ in the last bit and mean nothing.
    """
    parts = []
    for name, type_ in columns:
        if type_.upper() in ("DOUBLE", "FLOAT", "FLOAT64", "REAL", "FLOAT8"):
            parts.append(f"CAST({d.round_expr.format(col=name)} AS VARCHAR)")
        else:
            parts.append(f"CAST({name} AS VARCHAR)")
    return f"SELECT {', '.join(parts)} FROM {table}"


def compare_multisets(
    baseline_rows: list[tuple],
    candidate_rows: list[tuple],
    *,
    is_metric: bool,
    value_index: int | None,
) -> tuple[bool, str]:
    """Appendix 3.4 on mutated data.

    A P1 metric may gain rows, and every extra row must be NULL-valued. Nothing
    may go missing. Anything else is a mismatch. Returns ``(ok, note)``.
    """
    from collections import Counter  # noqa: PLC0415

    rb, rc = Counter(baseline_rows), Counter(candidate_rows)
    if rb == rc:
        return True, "identical"
    missing, extra = rb - rc, rc - rb
    if is_metric and value_index is not None and not missing:
        if all(row[value_index] is None for row in extra):
            return True, f"+{sum(extra.values())} NULL-valued rows (P1 row-set rule)"
    return False, (f"{sum(missing.values())} baseline rows missing, "
                   f"{sum(extra.values())} candidate rows differ")
