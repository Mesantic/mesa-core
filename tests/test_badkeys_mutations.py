# ------------------------------------------------------------------------
# mesa-core (c) 2026 Mesantic LLC. MIT License (see LICENSE).
# ------------------------------------------------------------------------
"""The bad-key mutations, per dialect — pure, no connection.

The statements are the appendix section 3.6 six, written once. Each zoo's
`tools/v2_gate.py badkeys` imports this rather than keeping a fourth copy.
"""
from __future__ import annotations

import pytest

from mesa_core.validate.badkeys import (
    BIGQUERY,
    DUCKDB,
    REDSHIFT,
    SNOWFLAKE,
    compare_multisets,
    copy_statements,
    mutations,
    row_multiset_sql,
    scratch_of,
)

SCRATCH_BQ = scratch_of(BIGQUERY, "scratch.orders", "scratch.lineitem")
SCRATCH_SF = scratch_of(SNOWFLAKE, "SCRATCH_DB.PUBLIC.ORDERS", "SCRATCH_DB.PUBLIC.LINEITEM")
SCRATCH_RS = scratch_of(REDSHIFT, "scratch_orders", "scratch_lineitem")
WRITABLE = (DUCKDB, SCRATCH_BQ, SCRATCH_SF, SCRATCH_RS)


def test_every_dialect_has_the_six_mutations():
    for d in WRITABLE:
        stmts = mutations(d)
        assert len(stmts) == 6, d.name
        assert sum(s.startswith("UPDATE") for s in stmts) == 3, d.name
        assert sum(s.startswith("DELETE") for s in stmts) == 3, d.name
        # The table the statement names is the dialect's own, not a hardcoded one.
        assert all(d.orders in s or d.lineitem in s for s in stmts), d.name


def test_mutations_use_mod_not_percent():
    """`%` is not portable to every Redshift/T-SQL type; MOD() is."""
    for d in WRITABLE:
        assert all("%" not in s for s in mutations(d)), d.name


@pytest.mark.parametrize("d", [BIGQUERY, SNOWFLAKE, REDSHIFT])
def test_a_cloud_dialect_refuses_its_real_source(d):
    """The defaults name the real or shared source. A bare call must not mutate it."""
    with pytest.raises(ValueError, match="scratch"):
        mutations(d)


def test_a_read_only_share_is_refused_even_when_marked_writable():
    shared = scratch_of(SNOWFLAKE, "SNOWFLAKE_SAMPLE_DATA.TPCH_SF1.ORDERS",
                        "SNOWFLAKE_SAMPLE_DATA.TPCH_SF1.LINEITEM")
    with pytest.raises(ValueError, match="read-only share"):
        mutations(shared)


def test_snowflake_scratch_tables_are_what_the_statements_name():
    assert all("SCRATCH_DB.PUBLIC." in s for s in mutations(SCRATCH_SF))


def test_bigquery_casts_to_string_not_varchar():
    sql = row_multiset_sql(SCRATCH_BQ, "ds.t", [("ID", "STRING"), ("V", "FLOAT64")])
    assert "AS STRING" in sql and "VARCHAR" not in sql


def test_copy_statements_per_dialect():
    rs = copy_statements("orders", "lineitem", SCRATCH_RS)
    assert rs[0].startswith("DROP TABLE IF EXISTS") and "CREATE TABLE" in rs[1]
    sf = copy_statements("SNOWFLAKE_SAMPLE_DATA.TPCH_SF1.ORDERS",
                         "SNOWFLAKE_SAMPLE_DATA.TPCH_SF1.LINEITEM", SCRATCH_SF)
    assert all(s.startswith("CREATE OR REPLACE TABLE SCRATCH_DB.PUBLIC.") for s in sf)
    with pytest.raises(ValueError):
        copy_statements("a", "b", SNOWFLAKE)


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
