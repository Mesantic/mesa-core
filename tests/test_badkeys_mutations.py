# ------------------------------------------------------------------------
# mesa-core (c) 2026 Mesantic LLC. MIT License (see LICENSE).
# ------------------------------------------------------------------------
"""The bad-key mutations, per dialect — pure, no connection.

The statements are the appendix section 3.6 six, written once. Each zoo's
`tools/v2_gate.py badkeys` imports this rather than keeping a fourth copy.
"""
from __future__ import annotations

from mesa_core.validate.badkeys import (
    BIGQUERY,
    DUCKDB,
    REDSHIFT,
    SNOWFLAKE,
    Dialect,
    compare_multisets,
    mutations,
    row_multiset_sql,
)

__all__ = [
    "Dialect", "DUCKDB", "BIGQUERY", "SNOWFLAKE", "REDSHIFT",
    "mutations", "row_multiset_sql", "compare_multisets",
]


def test_every_dialect_has_the_six_mutations():
    for d in (DUCKDB, BIGQUERY, SNOWFLAKE, REDSHIFT):
        stmts = mutations(d)
        assert len(stmts) == 6, d.name
        assert sum(s.startswith("UPDATE") for s in stmts) == 3, d.name
        assert sum(s.startswith("DELETE") for s in stmts) == 3, d.name
        # The table the statement names is the dialect's own, not a hardcoded one.
        assert all(d.orders in s or d.lineitem in s for s in stmts), d.name


def test_mutations_use_mod_not_percent():
    """`%` is not portable to every Redshift/T-SQL type; MOD() is."""
    for d in (DUCKDB, BIGQUERY, SNOWFLAKE, REDSHIFT):
        assert all("%" not in s for s in mutations(d)), d.name


def test_snowflake_names_are_fully_qualified_and_uppercase():
    stmts = mutations(SNOWFLAKE)
    assert all("SNOWFLAKE_SAMPLE_DATA.TPCH_SF1." in s for s in stmts)


def test_row_multiset_rounds_floats_and_casts_everything():
    sql = row_multiset_sql(DUCKDB, "main_mesa.t", [("ID", "VARCHAR"), ("Rate", "DOUBLE")])
    assert "CAST(ID AS VARCHAR)" in sql
    assert "ROUND(Rate, 6)" in sql
    assert sql.startswith("SELECT ") and " FROM main_mesa.t" in sql


def test_p1_extra_null_rows_pass():
    ok, note = compare_multisets([("a", "1")], [("a", "1"), ("b", None)],
                                 is_metric=True, value_index=1)
    assert ok and "NULL-valued" in note


def test_p1_extra_non_null_rows_fail():
    ok, note = compare_multisets([("a", "1")], [("a", "1"), ("b", "0")],
                                 is_metric=True, value_index=1)
    assert not ok and "differ" in note


def test_missing_rows_always_fail_even_for_a_metric():
    ok, _ = compare_multisets([("a", "1"), ("b", "2")], [("a", "1")],
                              is_metric=True, value_index=1)
    assert not ok


def test_non_metric_extra_rows_fail():
    ok, _ = compare_multisets([("a", "1")], [("a", "1"), ("b", None)],
                              is_metric=False, value_index=None)
    assert not ok
