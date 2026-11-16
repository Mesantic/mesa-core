# ------------------------------------------------------------------------
# mesa-core (c) 2026 Mesantic LLC. MIT License (see LICENSE).
# ------------------------------------------------------------------------
"""SPEC_117 S1A — parse the system keys a raw carries.

Four container forms, plus the two traps: a ``CAST(x AS STRING)`` inside a
struct body, and a mixed-case key name.
"""
from __future__ import annotations

import pytest

from mesa_core.validate.system_keys import parse_system_keys


class TestDuckDB:
    def test_struct_literal(self):
        sql = """
        SELECT
          Orders.o_orderkey AS ID
          , {
              'OrderKey':    Orders.o_orderkey,
              'CustomerKey': Orders.o_custkey
            } AS SystemIds
        FROM {{ source('tpch', 'orders') }} AS Orders
        """
        assert parse_system_keys(sql) == ("OrderKey", "CustomerKey")

    def test_cast_inside_the_struct_does_not_stop_the_scan(self):
        """The trap: a lazy regex stops at the first AS and finds nothing.

        `CAST(... AS VARCHAR)` is an ordinary thing to write inside a struct
        body, and it is what broke `_find_foreign_hashes` once already.
        """
        sql = """
        SELECT
          {
            'OrderKey':    CAST(Orders.o_orderkey AS VARCHAR),
            'CustomerKey': CAST(Orders.o_custkey AS VARCHAR)
          } AS SystemIds
        FROM {{ source('tpch', 'orders') }} AS Orders
        """
        assert parse_system_keys(sql) == ("OrderKey", "CustomerKey")

    def test_single_key(self):
        sql = "SELECT { 'CustomerKey': Customer.c_custkey } AS SystemIds FROM x"
        assert parse_system_keys(sql) == ("CustomerKey",)

    def test_four_keys(self):
        sql = """
        SELECT {
          'OrderKey':   LineItem.l_orderkey,
          'PartKey':    LineItem.l_partkey,
          'SuppKey':    LineItem.l_suppkey,
          'LineNumber': LineItem.l_linenumber
        } AS SystemIds
        """
        assert parse_system_keys(sql) == (
            "OrderKey", "PartKey", "SuppKey", "LineNumber")


class TestBigQuery:
    def test_struct_form(self):
        sql = """
        SELECT
          STRUCT(
            Orders.o_orderkey AS OrderKey,
            Orders.o_custkey AS CustomerKey
          ) AS SystemIds
        FROM `proj.dataset.orders` AS Orders
        """
        assert parse_system_keys(sql) == ("OrderKey", "CustomerKey")

    def test_nested_cast_does_not_confuse_the_member_alias(self):
        sql = """
        SELECT STRUCT(
          CAST(Orders.o_orderkey AS STRING) AS OrderKey,
          Orders.o_custkey AS CustomerKey
        ) AS SystemIds
        """
        assert parse_system_keys(sql) == ("OrderKey", "CustomerKey")


class TestSnowflake:
    def test_object_construct_keep_null(self):
        sql = """
        SELECT
          OBJECT_CONSTRUCT_KEEP_NULL(
            'OrderKey', Orders.o_orderkey,
            'CustomerKey', Orders.o_custkey
          ) AS SystemIds
        FROM TPCH.ORDERS AS Orders
        """
        assert parse_system_keys(sql) == ("OrderKey", "CustomerKey")

    def test_plain_object_construct(self):
        sql = """
        SELECT OBJECT_CONSTRUCT('OrderKey', o_orderkey, 'CustomerKey', o_custkey) AS SystemIds
        """
        assert parse_system_keys(sql) == ("OrderKey", "CustomerKey")


class TestFlat:
    def test_flat_prefix_columns(self):
        sql = """
        SELECT
          Orders.o_orderkey AS SystemIds_OrderKey,
          Orders.o_custkey  AS SystemIds_CustomerKey
        FROM orders AS Orders
        """
        assert parse_system_keys(sql) == ("OrderKey", "CustomerKey")

    def test_flat_and_struct_do_not_double_count(self):
        sql = """
        SELECT
          { 'CustomerKey': o_custkey } AS SystemIds,
          o_custkey AS SystemIds_CustomerKey
        """
        assert parse_system_keys(sql) == ("CustomerKey",)


class TestEdgeCases:
    def test_no_keys_is_an_empty_tuple_not_an_error(self):
        assert parse_system_keys("SELECT 1 AS ID FROM x") == ()

    def test_empty_sql(self):
        assert parse_system_keys("") == ()

    def test_mixed_case_key_name_is_preserved(self):
        """The key name is carried as-is — METRIC-003 matches on it exactly."""
        sql = "SELECT { 'customerKey': o_custkey } AS SystemIds"
        assert parse_system_keys(sql) == ("customerKey",)

    def test_legacy_source_keys_alias_is_not_read(self):
        """D-1: `SourceKeys` is the old name and is not a SystemIds container.

        A raw that still has `SourceKeys` and no `SystemIds` carries no system
        keys as far as the product is concerned — that is the migration signal.
        """
        sql = "SELECT { 'CustomerKey': o_custkey } AS SourceKeys"
        assert parse_system_keys(sql) == ()

    def test_unbalanced_parens_do_not_hang(self):
        sql = "SELECT STRUCT(o_orderkey AS OrderKey AS SystemIds"
        assert parse_system_keys(sql) == ()
