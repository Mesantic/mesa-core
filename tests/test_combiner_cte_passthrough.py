# ------------------------------------------------------------------------
# mesa-core (c) 2026 Mesantic LLC. MIT License (see LICENSE).
# ------------------------------------------------------------------------
"""SPEC_117 S1C — the combiner ratio rule sees through a CTE pass-through.

The bug this file pins:

    without it, migrating `customer_return_rate` to a CTE silently zero-fills
    customers who have no line items.

The ratio rule (SPEC_101 Slice 1b) says a metric whose terminal projection is a
division gets NO default, because NULL means "no data" and 0 means "zero". It
inspects only the outermost SELECT. That was correct while every ratio was
written inline. V2 moves the division into a CTE and the terminal projection
becomes a bare column reference — `Agg.Ratio` — so the rule sees no division
and zero-fills the ratio.

The fix resolves one hop: when a terminal projection is a bare column reference
to a CTE column, look into that CTE's projection and check it for a division.

The flag shape must keep its `0`. `IsLikelyMoveEvent` has a division inside a
CTE but its terminal projection is `CASE WHEN … THEN 1 ELSE 0 END` — a flag,
not a ratio, and a flag with no rows genuinely is 0.
"""
from __future__ import annotations

import pytest

from mesa_core.compiler.combiner import resolve_combiner_default


def _default(sql: str, **kwargs) -> str | None:
    return resolve_combiner_default(sql, None, dialect="snowflake", **kwargs)


# ── The V2 shape: the division lives in a CTE ──────────────────────────────

class TestCteRatio:
    def test_a_bare_cte_ratio_gets_no_default(self):
        """The failing case the spec names: `customer_return_rate` in V2 shape."""
        sql = """\
WITH LineStats AS (
  SELECT
    Orders.SystemIds.CustomerKey AS CustomerKey
    , SUM(CASE WHEN LineItem.ReturnFlag = 'R' THEN 1 ELSE 0 END) * 100.0
      / NULLIF(COUNT(LineItem.ID), 0) AS ReturnRate
  FROM {{ ref('raw_lineitem') }} AS LineItem
  GROUP BY 1
)
SELECT
  Customer.ID
  , LineStats.ReturnRate AS ReturnRate
FROM {{ ref('raw_customer') }} AS Customer
LEFT JOIN LineStats
  ON LineStats.CustomerKey = Customer.SystemIds.CustomerKey
"""
        assert _default(sql) is None, (
            "a ratio read through a CTE was zero-filled — NULL means no data")

    def test_a_bare_cte_total_still_gets_zero(self):
        """A total with no rows genuinely is 0. Only division changes the rule."""
        sql = """\
WITH OrderStats AS (
  SELECT
    Orders.SystemIds.CustomerKey AS CustomerKey
    , SUM(Orders.TotalPrice) AS TotalValue
  FROM {{ ref('raw_order') }} AS Orders
  GROUP BY 1
)
SELECT
  Customer.ID
  , OrderStats.TotalValue AS TotalValue
FROM {{ ref('raw_customer') }} AS Customer
LEFT JOIN OrderStats
  ON OrderStats.CustomerKey = Customer.SystemIds.CustomerKey
"""
        assert _default(sql) == "0"

    def test_a_bare_cte_count_still_gets_zero(self):
        sql = """\
WITH OrderCounts AS (
  SELECT
    Orders.SystemIds.CustomerKey AS CustomerKey
    , COUNT(DISTINCT Orders.ID) AS TotalOrderCount
  FROM {{ ref('raw_order') }} AS Orders
  GROUP BY 1
)
SELECT
  Customer.ID
  , OrderCounts.TotalOrderCount AS TotalOrderCount
FROM {{ ref('raw_customer') }} AS Customer
LEFT JOIN OrderCounts
  ON OrderCounts.CustomerKey = Customer.SystemIds.CustomerKey
"""
        assert _default(sql) == "0"


# ── The flag shape keeps its 0 ─────────────────────────────────────────────

class TestTheFlagShape:
    def test_a_flag_with_a_division_inside_a_cte_keeps_zero(self):
        """`IsLikelyMoveEvent`: a division in the CTE, a 0/1 flag at the top.

        A flag is not a ratio. Zero-filling it is correct — "no rows" means
        "not a move event", which is 0.
        """
        sql = """\
WITH EventStats AS (
  SELECT
    Events.SystemIds.CustomerKey AS CustomerKey
    , SUM(Events.MoveCount) / NULLIF(SUM(Events.EventCount), 0) AS MoveRatio
  FROM {{ ref('raw_event') }} AS Events
  GROUP BY 1
)
SELECT
  Customer.ID
  , CASE WHEN EventStats.MoveRatio > 0.5 THEN 1 ELSE 0 END AS IsLikelyMoveEvent
FROM {{ ref('raw_customer') }} AS Customer
LEFT JOIN EventStats
  ON EventStats.CustomerKey = Customer.SystemIds.CustomerKey
"""
        assert _default(sql) == "0", (
            "a 0/1 flag is not a ratio — it keeps its 0")

    def test_an_inline_flag_keeps_zero(self):
        """The pre-V2 shape must not change.

        A division inside a terminal `CASE WHEN … THEN 1 ELSE 0 END` is a flag,
        not a ratio. With no rows the CASE already yields 0 (NULL > 0.5 is
        NULL, which falls to ELSE), so no COALESCE is needed and none is added.
        """
        sql = """\
SELECT
  Customer.ID
  , CASE WHEN SUM(Events.MoveCount) / NULLIF(SUM(Events.EventCount), 0) > 0.5
      THEN 1 ELSE 0 END AS IsLikelyMoveEvent
FROM {{ ref('raw_customer') }} AS Customer
LEFT JOIN {{ ref('raw_event') }} AS Events
  ON Events.CustomerKey = Customer.SystemIds.CustomerKey
GROUP BY Customer.ID
"""
        # No default is applied — the CASE already produces 0 for no rows.
        assert _default(sql) is None


# ── The inline ratio still works ───────────────────────────────────────────

class TestTheInlineRatio:
    def test_an_inline_division_gets_no_default(self):
        sql = """\
SELECT
  Customer.ID
  , SUM(Orders.Returned) * 100.0 / NULLIF(COUNT(Orders.ID), 0) AS ReturnRate
FROM {{ ref('raw_customer') }} AS Customer
LEFT JOIN {{ ref('raw_order') }} AS Orders
  ON Orders.CustomerKey = Customer.SystemIds.CustomerKey
GROUP BY Customer.ID
"""
        assert _default(sql) is None

    def test_a_division_inside_an_aggregate_is_not_a_ratio(self):
        """`SUM(AmountCents / 100)` is a money total with a unit conversion."""
        sql = """\
SELECT
  Customer.ID
  , SUM(Orders.AmountCents / 100) AS TotalValue
FROM {{ ref('raw_customer') }} AS Customer
GROUP BY Customer.ID
"""
        assert _default(sql) == "0"


# ── The annotation still wins ──────────────────────────────────────────────

class TestTheAnnotation:
    def test_an_explicit_annotation_beats_the_cte_rule(self):
        sql = """\
WITH Stats AS (
  SELECT Orders.CustomerKey AS CustomerKey, SUM(Orders.A) / SUM(Orders.B) AS R
  FROM {{ ref('raw_order') }} AS Orders
  GROUP BY 1
)
SELECT Customer.ID, Stats.R AS R
FROM {{ ref('raw_customer') }} AS Customer
LEFT JOIN Stats ON Stats.CustomerKey = Customer.SystemIds.CustomerKey
"""
        assert resolve_combiner_default(sql, "0", dialect="snowflake") == "0"

    def test_a_none_annotation_still_means_null(self):
        sql = """\
WITH Stats AS (
  SELECT Orders.CustomerKey AS CustomerKey, SUM(Orders.A) AS T
  FROM {{ ref('raw_order') }} AS Orders
  GROUP BY 1
)
SELECT Customer.ID, Stats.T AS T
FROM {{ ref('raw_customer') }} AS Customer
LEFT JOIN Stats ON Stats.CustomerKey = Customer.SystemIds.CustomerKey
"""
        assert resolve_combiner_default(sql, "NONE", dialect="snowflake") is None


# ── Unparseable SQL still warns ────────────────────────────────────────────

class TestUnparseable:
    def test_unparseable_sql_falls_through_with_a_warning(self):
        warnings: list[str] = []
        _default("SELECT FROM WHERE ((", warnings=warnings, metric_label="X.Y")
        assert warnings, "a parse failure must never be silent"
        assert "could not parse" in warnings[0]
