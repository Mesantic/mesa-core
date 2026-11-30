# ------------------------------------------------------------------------
# mesa-core (c) 2026 Mesantic LLC. MIT License (see LICENSE).
# ------------------------------------------------------------------------
"""MESA-SEC-005 — a LEFT JOIN to a raw inside a CTE is the V2 shape, not a bug.

The rule exists to stop a metric LEFT JOINing another *metric* in its terminal
select, where a missing row silently becomes NULLs in the output. SPEC_117's V2
shape puts the other entity's raw inside a `WITH` CTE and LEFT JOINs it there,
which is required to preserve the original metric's null behaviour. The rule
fired on that shape and left three FAIL lines on a correct zoo.

These tests pin both directions: the CTE-internal raw join passes, and every
terminal metric-to-metric join still fails.
"""
from __future__ import annotations

from mesa_core.validate.security_rules import scan_metric_left_join


def _codes(sql: str) -> list[str]:
    return [f.rule_code for f in scan_metric_left_join(sql, is_metric_layer=True)]


# ── must NOT fire: the V2 shape ─────────────────────────────────────────────

def test_left_join_to_raw_inside_cte_is_allowed():
    """supplier_average_lead_time, verbatim shape from model_zoo."""
    sql = """
    WITH LeadTimeBySupplier AS (
      SELECT
        LineItem.SystemIds.SuppKey AS SuppKey
        , ROUND(AVG(CAST(LineItem.ShipDate - Orders.OrderDate AS INT)), 1) AS AverageLeadTime
      FROM {{ ref('raw_lineitem') }} AS LineItem
      LEFT JOIN {{ ref('raw_order') }} AS Orders
        ON LineItem.SystemIds.OrderKey = Orders.SystemIds.OrderKey
      GROUP BY 1
    )
    SELECT
      Supplier.ID
      , LeadTimeBySupplier.AverageLeadTime AS AverageLeadTime
    FROM {{ ref('raw_supplier') }} AS Supplier
    LEFT JOIN LeadTimeBySupplier
      ON LeadTimeBySupplier.SuppKey = Supplier.SystemIds.SuppKey
    """
    assert _codes(sql) == []


def test_left_join_to_raw_inside_cte_with_suffix_naming():
    """The same shape in the quickstart's `OrderRaw` naming style."""
    sql = """
    WITH LineByOrder AS (
      SELECT Line.OrderKey AS OrderKey, SUM(Line.ExtendedPrice) AS Total
      FROM {{ ref('LineItemRaw') }} AS Line
      LEFT JOIN {{ ref('OrderRaw') }} AS Ord ON Ord.OrderKey = Line.OrderKey
      GROUP BY 1
    )
    SELECT o.ID, c.Total AS Total
    FROM {{ ref('OrderRaw') }} AS o
    LEFT JOIN LineByOrder AS c ON c.OrderKey = o.OrderKey
    """
    assert _codes(sql) == []


def test_left_join_to_combiner_inside_cte_is_allowed():
    """A CTE may read a combiner; the terminal select is what the rule guards."""
    sql = """
    WITH Base AS (
      SELECT m.ID AS ID, m.TotalLifetimeValue AS LTV
      FROM {{ ref('customer_metrics') }} AS m
      LEFT JOIN {{ ref('raw_customer') }} AS c ON c.ID = m.ID
    )
    SELECT b.ID, b.LTV AS LTV FROM Base AS b
    """
    assert _codes(sql) == []


# ── must still fire: the terminal metric-to-metric join ─────────────────────

def test_left_join_to_combiner_in_terminal_select_fires():
    """customer_is_high_value's shape — a metric reading a combiner, no CTE."""
    sql = """
    SELECT
      Customer.ID
      , CASE WHEN CustomerMetrics.TotalLifetimeValue > 0 THEN TRUE ELSE FALSE END AS IsHighValue
    FROM {{ ref('raw_customer') }} AS Customer
    LEFT JOIN {{ ref('customer_metrics') }} AS CustomerMetrics
      ON Customer.ID = CustomerMetrics.ID
    """
    assert _codes(sql) == ["MESA-SEC-005"]


def test_left_join_to_metric_in_terminal_select_fires():
    sql = """
    SELECT a.ID, b.Value AS Value
    FROM {{ ref('raw_order') }} AS a
    LEFT JOIN {{ ref('order_total_line_items') }} AS b ON b.ID = a.ID
    """
    assert _codes(sql) == ["MESA-SEC-005"]


def test_right_join_to_metric_in_terminal_select_fires():
    sql = """
    SELECT a.ID, b.Value AS Value
    FROM {{ ref('raw_order') }} AS a
    RIGHT JOIN {{ ref('order_total_line_items') }} AS b ON b.ID = a.ID
    """
    assert _codes(sql) == ["MESA-SEC-005"]


def test_left_join_to_raw_in_terminal_select_still_fires():
    """A raw in the terminal FROM is METRIC-001's job, but the join is still
    a LEFT JOIN to a ref() in the metric layer — the rule keeps firing."""
    sql = """
    SELECT o.ID, l.Quantity AS Quantity
    FROM {{ ref('raw_order') }} AS o
    LEFT JOIN {{ ref('raw_lineitem') }} AS l ON l.OrderKey = o.OrderKey
    """
    assert _codes(sql) == ["MESA-SEC-005"]


def test_inner_join_never_fires():
    sql = """
    SELECT a.ID, b.Value AS Value
    FROM {{ ref('raw_order') }} AS a
    JOIN {{ ref('order_total_line_items') }} AS b ON b.ID = a.ID
    """
    assert _codes(sql) == []


def test_non_metric_layer_never_fires():
    sql = """
    SELECT a.ID FROM {{ ref('raw_order') }} AS a
    LEFT JOIN {{ ref('customer_metrics') }} AS b ON b.ID = a.ID
    """
    assert scan_metric_left_join(sql, is_metric_layer=False) == []
