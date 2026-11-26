# ------------------------------------------------------------------------
# mesa-core (c) 2026 Mesantic LLC. MIT License (see LICENSE).
# ------------------------------------------------------------------------
"""SPEC_117 S1F — the cross-entity composers.

The spec's golden-test list, in its own words:

    for each of DuckDB, Snowflake, BigQuery, flat — the composed
    `part_total_distinct_orders` equals §1.2 exactly (after the dialect's read
    syntax); the composed `customer_total_order_count` equals §1.3;
    `compose_*` with an empty key dict raises; Snowflake `system_key_read`
    without a type raises; none of the output contains `SELECT *`; and every
    composed SQL passes `analyze_metric_shape` with zero METRIC-001/002
    findings.

That last clause is the one that matters. A composer that emits SQL the
scorecard then flags is worse than no composer — it teaches the wrong shape and
the author has to fight the tool. So every composed metric is run back through
the parser and the two checks that judge where the second entity sits.
"""
from __future__ import annotations

import pytest

from mesa_core.compiler.cross_entity import (
    FLAT_KEY_PREFIX,
    SYSTEM_IDS_ALIAS,
    compose_child_aggregate_metric,
    compose_filtered_flag_metric,
    compose_global_scalar_metric,
    system_ids_items,
    system_key_read,
)
from mesa_core.validate.metric_shape import analyze_metric_shape

DIALECTS = ["DuckDB", "Snowflake", "BigQuery", "Redshift", "Synapse"]

#: The read syntax each dialect produces for `Orders.SystemIds.CustomerKey`.
READ = {
    "DuckDB": "Orders.SystemIds.CustomerKey",
    "Snowflake": "Orders.SystemIds:CustomerKey::VARCHAR",
    "BigQuery": "Orders.SystemIds.CustomerKey",
    "Redshift": "Orders.SystemIds.CustomerKey",
    "Synapse": "Orders.SystemIds_CustomerKey",
}


def _compose(dialect: str, **overrides) -> str:
    kwargs = dict(
        anchor_model="raw_customer",
        related_model="raw_order",
        anchor_alias="Customer",
        related_alias="Orders",
        anchor_key="CustomerKey",
        related_key="CustomerKey",
        metric_name="TotalOrderCount",
        agg_expr="COUNT(DISTINCT Orders.ID)",
        coalesce_default="0",
        dialect=dialect,
        key_type="VARCHAR",
    )
    kwargs.update(overrides)
    return compose_child_aggregate_metric(**kwargs)


# ── system_ids_items ───────────────────────────────────────────────────────

class TestSystemIdsItems:
    def test_duckdb_struct_literal(self):
        assert system_ids_items("DuckDB", {"CustomerKey": "O.o_custkey"}) == (
            "{'CustomerKey': O.o_custkey}")

    def test_snowflake_object_construct(self):
        assert system_ids_items("Snowflake", {"CustomerKey": "O.o_custkey"}) == (
            "OBJECT_CONSTRUCT_KEEP_NULL('CustomerKey', O.o_custkey)")

    def test_bigquery_struct(self):
        assert system_ids_items("BigQuery", {"CustomerKey": "O.o_custkey"}) == (
            "STRUCT(O.o_custkey AS CustomerKey)")

    def test_redshift_object(self):
        assert system_ids_items("Redshift", {"CustomerKey": "O.o_custkey"}) == (
            "OBJECT('CustomerKey', O.o_custkey)")

    def test_flat_warehouse_emits_select_items(self):
        """Synapse has no nested type, so the key is a flat column."""
        out = system_ids_items("Synapse", {"CustomerKey": "O.o_custkey"})
        assert out == f"O.o_custkey AS {FLAT_KEY_PREFIX}CustomerKey"
        assert "OBJECT_CONSTRUCT" not in out
        assert "STRUCT(" not in out

    def test_multiple_keys_keep_order(self):
        out = system_ids_items(
            "DuckDB", {"OrderKey": "L.l_orderkey", "PartKey": "L.l_partkey"})
        assert out == "{'OrderKey': L.l_orderkey, 'PartKey': L.l_partkey}"

    def test_empty_dict_raises(self):
        with pytest.raises(ValueError, match="at least one key"):
            system_ids_items("DuckDB", {})

    def test_empty_expression_raises(self):
        with pytest.raises(ValueError, match="empty expression"):
            system_ids_items("DuckDB", {"CustomerKey": "  "})

    def test_unknown_dialect_raises(self):
        with pytest.raises(ValueError, match="unknown dialect"):
            system_ids_items("Oracle", {"CustomerKey": "x"})

    def test_keys_are_never_hashed(self):
        """A key is carried as-is. A hash here would be STRUCT-008."""
        for dialect in DIALECTS:
            out = system_ids_items(dialect, {"CustomerKey": "O.o_custkey"})
            assert "SHA" not in out.upper()
            assert "MD5" not in out.upper()


# ── system_key_read ────────────────────────────────────────────────────────

class TestSystemKeyRead:
    @pytest.mark.parametrize("dialect", DIALECTS)
    def test_read_matches_the_dialect(self, dialect):
        assert system_key_read(
            dialect, "Orders", "CustomerKey", "VARCHAR") == READ[dialect]

    def test_snowflake_without_type_raises(self):
        """SystemIds is VARIANT; an uncast read compares VARIANT to VARCHAR."""
        with pytest.raises(ValueError, match="needs a type"):
            system_key_read("Snowflake", "Orders", "CustomerKey")

    def test_snowflake_with_type_casts(self):
        assert system_key_read(
            "Snowflake", "Orders", "CustomerKey", "VARCHAR") == (
            "Orders.SystemIds:CustomerKey::VARCHAR")

    def test_other_dialects_ignore_type(self):
        assert system_key_read("DuckDB", "Orders", "CustomerKey") == (
            "Orders.SystemIds.CustomerKey")

    def test_empty_alias_raises(self):
        with pytest.raises(ValueError, match="table alias"):
            system_key_read("DuckDB", "", "CustomerKey")

    def test_empty_key_raises(self):
        with pytest.raises(ValueError, match="key name"):
            system_key_read("DuckDB", "Orders", "")


# ── P2: customer_total_order_count (appendix §1.3) ─────────────────────────

class TestComposeChildAggregate:
    def test_duckdb_matches_the_appendix(self):
        """The composed metric is the appendix §1.3 SQL, modulo whitespace."""
        out = _compose("DuckDB")
        assert "WITH OrdersByCustomer AS (" in out
        assert "Orders.SystemIds.CustomerKey AS CustomerKey" in out
        assert "COUNT(DISTINCT Orders.ID) AS TotalOrderCount" in out
        assert "FROM {{ ref('raw_order') }} AS Orders" in out
        assert "GROUP BY 1" in out
        assert "FROM {{ ref('raw_customer') }} AS Customer" in out
        assert "LEFT JOIN OrdersByCustomer" in out
        assert ("ON OrdersByCustomer.CustomerKey = "
                "Customer.SystemIds.CustomerKey") in out
        assert "COALESCE(OrdersByCustomer.TotalOrderCount, 0)" in out

    def test_the_anchor_is_the_only_terminal_from(self):
        """The whole point: the related entity is not in the terminal FROM."""
        out = _compose("DuckDB")
        terminal = out.split(")\nSELECT", 1)[1]
        assert "raw_customer" in terminal
        assert "raw_order" not in terminal

    def test_no_coalesce_when_none_given(self):
        """P1 keeps the original's absence of COALESCE — adding one changes
        the metric table's contents."""
        out = _compose("DuckDB", coalesce_default=None)
        assert "COALESCE" not in out

    def test_where_goes_inside_the_cte(self):
        out = _compose("DuckDB", where="Orders.OrderStatus = 'F'")
        cte_body = out.split(")\nSELECT", 1)[0]
        assert "WHERE Orders.OrderStatus = 'F'" in cte_body
        terminal = out.split(")\nSELECT", 1)[1]
        assert "OrderStatus" not in terminal

    def test_same_model_raises(self):
        with pytest.raises(ValueError, match="same model"):
            _compose("DuckDB", related_model="raw_customer")

    def test_empty_agg_raises(self):
        with pytest.raises(ValueError, match="agg_expr"):
            _compose("DuckDB", agg_expr="")

    @pytest.mark.parametrize("dialect", DIALECTS)
    def test_no_select_star(self, dialect):
        assert "SELECT *" not in _compose(dialect).upper()

    @pytest.mark.parametrize("dialect", DIALECTS)
    def test_composed_sql_passes_the_shape_checks(self, dialect):
        """The spec's clause: zero METRIC-001/002 findings on composed SQL."""
        out = _compose(dialect)
        shape = analyze_metric_shape(
            out, "Customer", dialect, ("Customer", "Order"))
        assert shape.parsed, shape.parse_error
        assert shape.other_entities_terminal == (), (
            f"{dialect}: the related entity reached the terminal FROM")
        assert shape.other_entities_in_subqueries == (), (
            f"{dialect}: the related entity reached a subquery")
        assert shape.system_ids_in_output == (), (
            f"{dialect}: a SystemIds path reached the output columns")
        assert shape.terminal_on_filters == (), (
            f"{dialect}: a filter sat in the terminal ON")


# ── P1: part_total_distinct_orders (appendix §1.2) ─────────────────────────

class TestComposeP1:
    def test_p1_shape(self):
        out = compose_child_aggregate_metric(
            anchor_model="raw_part",
            related_model="raw_lineitem",
            anchor_alias="Part",
            related_alias="LineItem",
            anchor_key="PartKey",
            related_key="PartKey",
            metric_name="TotalDistinctOrders",
            agg_expr="COUNT(DISTINCT LineItem.SystemIds.OrderKey)",
            dialect="DuckDB",
        )
        assert "FROM {{ ref('raw_part') }} AS Part" in out
        assert "FROM {{ ref('raw_lineitem') }} AS LineItem" in out
        assert "COALESCE" not in out
        terminal = out.split(")\nSELECT", 1)[1]
        assert "raw_lineitem" not in terminal

    def test_p1_passes_the_shape_checks(self):
        out = compose_child_aggregate_metric(
            anchor_model="raw_part",
            related_model="raw_lineitem",
            anchor_alias="Part",
            related_alias="LineItem",
            anchor_key="PartKey",
            related_key="PartKey",
            metric_name="TotalDistinctOrders",
            agg_expr="COUNT(DISTINCT LineItem.SystemIds.OrderKey)",
            dialect="DuckDB",
        )
        shape = analyze_metric_shape(
            out, "Part", "DuckDB", ("Part", "LineItem"))
        assert shape.parsed, shape.parse_error
        assert shape.other_entities_terminal == ()


# ── The filtered-flag shape (appendix §1.6) ────────────────────────────────

class TestComposeFilteredFlag:
    def _compose_flag(self, dialect="DuckDB"):
        return compose_filtered_flag_metric(
            anchor_model="raw_order",
            related_model="raw_customer",
            anchor_alias="Orders",
            related_alias="Customer",
            anchor_key="CustomerKey",
            related_key="CustomerKey",
            metric_name="IsOrderFromSegment",
            predicate="Customer.MarketSegment = 'BUILDING'",
            dialect=dialect,
            key_type="VARCHAR",
        )

    def test_flag_shape(self):
        out = self._compose_flag()
        assert "CASE WHEN CustomerMatchingOrders.CustomerKey IS NOT NULL "
        assert "THEN 1 ELSE 0 END AS IsOrderFromSegment" in out
        assert "FROM {{ ref('raw_order') }} AS Orders" in out

    def test_predicate_is_inside_the_cte(self):
        out = self._compose_flag()
        cte_body = out.split(")\nSELECT", 1)[0]
        assert "MarketSegment = 'BUILDING'" in cte_body
        terminal = out.split(")\nSELECT", 1)[1]
        assert "MarketSegment" not in terminal

    def test_flag_passes_the_shape_checks(self):
        out = self._compose_flag()
        shape = analyze_metric_shape(
            out, "Order", "DuckDB", ("Order", "Customer"))
        assert shape.parsed, shape.parse_error
        assert shape.other_entities_terminal == ()
        assert shape.terminal_on_filters == ()

    def test_empty_predicate_raises(self):
        with pytest.raises(ValueError, match="predicate"):
            compose_filtered_flag_metric(
                anchor_model="raw_order", related_model="raw_customer",
                anchor_alias="Orders", related_alias="Customer",
                anchor_key="CustomerKey", related_key="CustomerKey",
                metric_name="X", predicate="", dialect="DuckDB")


# ── P4: the global scalar (appendix §1.5) ──────────────────────────────────

class TestComposeGlobalScalar:
    def _compose_scalar(self, dialect="DuckDB"):
        return compose_global_scalar_metric(
            anchor_model="raw_customer",
            related_model="raw_order",
            anchor_alias="Customer",
            related_alias="Orders",
            anchor_key="CustomerKey",
            related_key="CustomerKey",
            metric_name="DaysSinceLastOrder",
            scalar_expr="MAX(Orders.OrderDate)",
            value_expr=("datediff('day', LastOrderByCustomer.DaysSinceLastOrder, "
                        "AsOfValue.DaysSinceLastOrder)"),
            dialect=dialect,
            key_type="VARCHAR",
        )

    def test_two_ctes_and_a_cross_join(self):
        out = self._compose_scalar()
        assert "WITH OrdersByCustomer AS (" in out
        assert ", AsOfValue AS (" in out
        assert "CROSS JOIN AsOfValue" in out
        assert "LEFT JOIN OrdersByCustomer" in out

    def test_the_scalar_cte_is_not_named_asof(self):
        """`ASOF` is a DuckDB keyword, so `WITH AsOf AS (...)` is a Parser Error.

        SPEC_117's appendix spells it `AsOf`; that spelling does not run on the
        engine the zoo gate uses.
        """
        out = self._compose_scalar()
        assert "AsOf AS (" not in out
        assert "AsOfValue AS (" in out

    def test_a_reserved_scalar_cte_name_raises(self):
        with pytest.raises(ValueError, match="reserved word"):
            compose_global_scalar_metric(
                anchor_model="raw_customer", related_model="raw_order",
                anchor_alias="Customer", related_alias="Orders",
                anchor_key="CustomerKey", related_key="CustomerKey",
                metric_name="X", scalar_expr="MAX(x)", value_expr="y",
                dialect="DuckDB", scalar_cte_name="AsOf")
    def test_the_scalar_cte_has_no_group_by(self):
        """No key and no GROUP BY is what makes it a scalar CTE (METRIC-005)."""
        out = self._compose_scalar()
        asof = out.split(", AsOfValue AS (", 1)[1].split(")\nSELECT", 1)[0]
        assert "GROUP BY" not in asof

    def test_scalar_passes_the_shape_checks(self):
        out = self._compose_scalar()
        shape = analyze_metric_shape(
            out, "Customer", "DuckDB", ("Customer", "Order"))
        assert shape.parsed, shape.parse_error
        assert shape.other_entities_terminal == ()
        assert shape.scalar_ctes, "the AsOf CTE must read as a scalar CTE"

    def test_colliding_cte_names_raise(self):
        with pytest.raises(ValueError, match="same name"):
            compose_global_scalar_metric(
                anchor_model="raw_customer", related_model="raw_order",
                anchor_alias="Customer", related_alias="Orders",
                anchor_key="CustomerKey", related_key="CustomerKey",
                metric_name="X", scalar_expr="MAX(x)", value_expr="y",
                dialect="DuckDB", cte_name="AsOf", scalar_cte_name="AsOf")


# ── The output contract every composer shares ──────────────────────────────

class TestOutputContract:
    @pytest.mark.parametrize("dialect", DIALECTS)
    def test_exactly_two_output_columns(self, dialect):
        """A metric's terminal projection is `<Anchor>.ID` and the value."""
        out = _compose(dialect)
        shape = analyze_metric_shape(
            out, "Customer", dialect, ("Customer", "Order"))
        assert shape.parsed, shape.parse_error
        assert len(shape.output_columns) == 2, shape.output_columns

    @pytest.mark.parametrize("dialect", DIALECTS)
    def test_no_system_key_in_the_output(self, dialect):
        """METRIC-002: the key lives in the CTE and the ON, never the output."""
        out = _compose(dialect)
        shape = analyze_metric_shape(
            out, "Customer", dialect, ("Customer", "Order"))
        assert shape.parsed, shape.parse_error
        assert shape.system_ids_in_output == ()
