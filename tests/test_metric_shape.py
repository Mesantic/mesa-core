# ------------------------------------------------------------------------
# mesa-core (c) 2026 Mesantic LLC. MIT License (see LICENSE).
# ------------------------------------------------------------------------
"""SPEC_117 S1B — metric_shape reads structure, not text.

The test that matters is `TestV1vsV2`. Both metrics contain
``ref('raw_order')``; only one is a violation. If the parser can't tell them
apart, every check built on it is worthless, and the scorecard keeps warning
about the shape the spec requires.
"""
from __future__ import annotations

import pytest

from mesa_core.validate.metric_shape import (
    analyze_metric_shape,
    normalize_dialect,
)


# ── The two shapes, side by side ────────────────────────────────────────────

V1_METRIC = """\
-- METRIC: TotalOrderCount
-- Owner: Sales Team
SELECT
  Customer.ID
  , COALESCE(COUNT(DISTINCT Orders.ID), 0) AS TotalOrderCount
FROM {{ ref('raw_customer') }} AS Customer
LEFT JOIN {{ ref('raw_order') }} AS Orders
  ON Customer.ID = Orders.CustomerID
GROUP BY Customer.ID
"""

V2_METRIC = """\
-- METRIC: TotalOrderCount
-- Owner: Sales Team
WITH OrderByCustomer AS (
  SELECT
    Orders.SystemIds.CustomerKey AS CustomerKey
    , COUNT(DISTINCT Orders.ID) AS TotalOrderCount
  FROM {{ ref('raw_order') }} AS Orders
  GROUP BY 1
)
SELECT
  Customer.ID
  , COALESCE(OrderByCustomer.TotalOrderCount, 0) AS TotalOrderCount
FROM {{ ref('raw_customer') }} AS Customer
LEFT JOIN OrderByCustomer
  ON OrderByCustomer.CustomerKey = Customer.SystemIds.CustomerKey
"""


class TestV1vsV2:
    """The whole reason this module exists."""

    def test_v1_puts_the_other_entity_in_the_terminal_from(self):
        shape = analyze_metric_shape(V1_METRIC, "Customer", "duckdb")
        assert shape.parsed
        assert shape.other_entities_terminal == ("order",)
        assert shape.other_entities_in_ctes == ()

    def test_v2_puts_the_other_entity_only_inside_a_cte(self):
        shape = analyze_metric_shape(V2_METRIC, "Customer", "duckdb")
        assert shape.parsed
        assert shape.other_entities_terminal == (), (
            "a V2 metric must not report a terminal cross-entity read")
        assert shape.other_entities_in_ctes == ("order",)

    def test_both_read_the_same_model(self):
        """The point: the text is identical, the shape is not."""
        v1 = analyze_metric_shape(V1_METRIC, "Customer", "duckdb")
        v2 = analyze_metric_shape(V2_METRIC, "Customer", "duckdb")
        assert "raw_order" in [r.model for r in v1.terminal_relations]
        assert "raw_order" in [r.model for c in v2.ctes for r in c.relations]
        # Same model, opposite verdict.
        assert v1.other_entities_terminal != v2.other_entities_terminal

    def test_v2_terminal_from_is_the_anchor_alone(self):
        shape = analyze_metric_shape(V2_METRIC, "Customer", "duckdb")
        models = [r.model for r in shape.terminal_relations]
        assert models == ["raw_customer", "OrderByCustomer"]
        # The CTE is recorded as a CTE, not as a model.
        cte_rel = [r for r in shape.terminal_relations if r.is_cte]
        assert len(cte_rel) == 1 and cte_rel[0].model == "OrderByCustomer"


class TestAnchorResolution:
    def test_anchor_matches_case_insensitively(self):
        for anchor in ("Customer", "customer", "CUSTOMER"):
            shape = analyze_metric_shape(V2_METRIC, anchor, "duckdb")
            assert shape.other_entities_terminal == ()

    def test_own_entity_is_never_an_other_entity(self):
        shape = analyze_metric_shape(V1_METRIC, "Customer", "duckdb")
        assert "customer" not in shape.other_entities_terminal


class TestTerminalOnFilters:
    """A filter in the terminal ON is METRIC-001's second half."""

    def test_plain_key_equality_is_a_join_key(self):
        shape = analyze_metric_shape(V1_METRIC, "Customer", "duckdb")
        assert shape.terminal_on_filters == ()
        assert len(shape.terminal_join_keys) == 1

    def test_a_filter_in_the_terminal_on_is_reported(self):
        sql = """\
SELECT Orders.ID, 1 AS X
FROM {{ ref('raw_order') }} AS Orders
LEFT JOIN {{ ref('raw_customer') }} AS Customer
  ON Customer.SystemIds.CustomerKey = Orders.SystemIds.CustomerKey
 AND Customer.MarketSegment = 'BUILDING'
"""
        shape = analyze_metric_shape(sql, "Order", "duckdb")
        assert len(shape.terminal_on_filters) == 1
        assert "MarketSegment" in shape.terminal_on_filters[0]

    def test_the_same_filter_inside_a_cte_is_not_reported(self):
        """The V2 shape: the filter lives in the CTE, which is correct."""
        sql = """\
WITH SegmentCustomers AS (
  SELECT Customer.SystemIds.CustomerKey AS CustomerKey
  FROM {{ ref('raw_customer') }} AS Customer
  WHERE Customer.MarketSegment = 'BUILDING'
)
SELECT Orders.ID, 1 AS X
FROM {{ ref('raw_order') }} AS Orders
LEFT JOIN SegmentCustomers
  ON SegmentCustomers.CustomerKey = Orders.SystemIds.CustomerKey
"""
        shape = analyze_metric_shape(sql, "Order", "duckdb")
        assert shape.terminal_on_filters == ()
        assert shape.other_entities_terminal == ()


class TestSystemIdsInOutput:
    def test_a_key_in_the_output_is_reported(self):
        sql = """\
SELECT
  Customer.ID
  , Customer.SystemIds.CustomerKey AS CustomerKey
  , 1 AS X
FROM {{ ref('raw_customer') }} AS Customer
"""
        shape = analyze_metric_shape(sql, "Customer", "duckdb")
        assert shape.system_ids_in_output == ("CustomerKey",)

    def test_a_key_used_only_as_a_join_key_is_not_reported(self):
        shape = analyze_metric_shape(V2_METRIC, "Customer", "duckdb")
        assert shape.system_ids_in_output == ()

    def test_flat_system_ids_column_is_reported(self):
        """Redshift carries the key flat; the check must still see it."""
        sql = """\
SELECT
  Customer.ID
  , Customer.SystemIds_CustomerKey AS CustomerKey
FROM {{ ref('raw_customer') }} AS Customer
"""
        shape = analyze_metric_shape(sql, "Customer", "redshift")
        assert shape.system_ids_in_output == ("CustomerKey",)


class TestScalarCtes:
    """C5 / D-4 — a global scalar with no key to join on. Allowed, info."""

    def test_a_scalar_cte_is_recognised(self):
        sql = """\
WITH LastOrderByCustomer AS (
  SELECT Orders.SystemIds.CustomerKey AS CustomerKey
       , MAX(Orders.OrderDate) AS LastOrderDate
  FROM {{ ref('raw_order') }} AS Orders
  GROUP BY 1
)
, AsOf AS (
  SELECT MAX(OrderDate) AS AsOfDate
  FROM {{ ref('raw_order') }}
)
SELECT
  Customer.ID
  , datediff('day', LastOrderByCustomer.LastOrderDate, AsOf.AsOfDate) AS D
FROM {{ ref('raw_customer') }} AS Customer
LEFT JOIN LastOrderByCustomer
  ON LastOrderByCustomer.CustomerKey = Customer.SystemIds.CustomerKey
CROSS JOIN AsOf
"""
        shape = analyze_metric_shape(sql, "Customer", "duckdb")
        assert shape.scalar_ctes == ("AsOf",)
        # The keyed CTE is not scalar — it has a GROUP BY.
        assert "LastOrderByCustomer" not in shape.scalar_ctes

    def test_a_keyed_aggregate_cte_is_not_scalar(self):
        shape = analyze_metric_shape(V2_METRIC, "Customer", "duckdb")
        assert shape.scalar_ctes == ()


class TestMultiEntityCtes:
    """C6 / D-3 — one CTE reading two non-anchor entities. Allowed, info."""

    def test_a_multi_entity_cte_is_recognised(self):
        sql = """\
WITH LineStatsByCustomer AS (
  SELECT
    Orders.SystemIds.CustomerKey AS CustomerKey
    , COUNT(LineItem.ID) AS LineCount
  FROM {{ ref('raw_order') }} AS Orders
  JOIN {{ ref('raw_lineitem') }} AS LineItem
    ON LineItem.SystemIds.OrderKey = Orders.SystemIds.OrderKey
  GROUP BY 1
)
SELECT Customer.ID, LineStatsByCustomer.LineCount AS N
FROM {{ ref('raw_customer') }} AS Customer
LEFT JOIN LineStatsByCustomer
  ON LineStatsByCustomer.CustomerKey = Customer.SystemIds.CustomerKey
"""
        shape = analyze_metric_shape(sql, "Customer", "duckdb")
        assert shape.multi_entity_ctes == ("LineStatsByCustomer",)
        assert shape.other_entities_terminal == ()


class TestNeverRaises:
    """A check that gets parsed=False reports info, never a pass."""

    def test_garbage_returns_parsed_false(self):
        shape = analyze_metric_shape("SELECT FROM WHERE ((", "Customer", "duckdb")
        assert shape.parsed is False
        assert shape.parse_error

    def test_empty_sql_returns_parsed_false(self):
        shape = analyze_metric_shape("", "Customer", "duckdb")
        assert shape.parsed is False
        assert "empty" in (shape.parse_error or "").lower()

    def test_whitespace_only_returns_parsed_false(self):
        shape = analyze_metric_shape("   \n\t  ", "Customer", "duckdb")
        assert shape.parsed is False

    def test_an_unknown_macro_does_not_break_the_parse(self):
        """A macro becomes an opaque identifier; the rest still parses."""
        sql = """\
SELECT Customer.ID, {{ my_macro('x') }} AS X
FROM {{ ref('raw_customer') }} AS Customer
"""
        shape = analyze_metric_shape(sql, "Customer", "duckdb")
        assert shape.parsed is True
        assert [r.model for r in shape.terminal_relations] == ["raw_customer"]


class TestDialects:
    @pytest.mark.parametrize("warehouse,expected", [
        ("Snowflake", "snowflake"),
        ("BigQuery", "bigquery"),
        ("Redshift", "redshift"),
        ("DuckDB", "duckdb"),
        ("Synapse", "tsql"),
        ("AzureSQLDatabase", "tsql"),
        ("", ""),
        (None, ""),
    ])
    def test_warehouse_names_map_to_sqlglot_dialects(self, warehouse, expected):
        assert normalize_dialect(warehouse) == expected

    def test_an_unknown_warehouse_falls_back_to_generic(self):
        assert normalize_dialect("SomeNewWarehouse") == ""

    def test_snowflake_object_access_parses(self):
        """`A.SystemIds:CustomerKey::NUMBER` is Snowflake's read syntax."""
        sql = """\
WITH OrderByCustomer AS (
  SELECT Orders.SystemIds:CustomerKey::NUMBER AS CustomerKey
       , COUNT(*) AS N
  FROM {{ ref('raw_order') }} AS Orders
  GROUP BY 1
)
SELECT Customer.ID, OrderByCustomer.N AS N
FROM {{ ref('raw_customer') }} AS Customer
LEFT JOIN OrderByCustomer
  ON OrderByCustomer.CustomerKey = Customer.SystemIds:CustomerKey::NUMBER
"""
        shape = analyze_metric_shape(sql, "Customer", "snowflake")
        assert shape.parsed, shape.parse_error
        assert shape.other_entities_terminal == ()


class TestNameCollision:
    """The same column name on two entities must not confuse the parser.

    `CustomerKey` exists on both `raw_order` and `raw_customer`. The parser
    follows the relation, not the column name.
    """

    def test_shared_key_name_does_not_create_a_false_other_entity(self):
        shape = analyze_metric_shape(V2_METRIC, "Customer", "duckdb")
        # Both sides of the join carry `CustomerKey`; only `raw_order` is other.
        assert shape.other_entities_terminal == ()
        assert shape.other_entities_in_ctes == ("order",)
