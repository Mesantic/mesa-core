# ------------------------------------------------------------------------
# mesa-core (c) 2026 Mesantic LLC. MIT License (see LICENSE).
# ------------------------------------------------------------------------
"""SPEC_117 S1B — STRUCT-003 after the cross-entity branch was removed.

The change this file pins: STRUCT-003 used to warn on **every** metric whose
``ref()`` ended in ``Raw`` and wasn't its own entity. That is the sanctioned V2
shape — a CTE over the other entity's raw — so the check warned on the exact
code the spec requires. The zoo, which is the reference implementation, scored
34 warnings on itself.

The branch is gone. METRIC-001 owns that question now, because it can tell
*where* the second entity sits. What STRUCT-003 still owns is the two tier
violations it can actually judge from a ``ref()``:

  * a view reading a raw model directly — a view is the consumer tier and
    should read the wide;
  * a metric reading a wide model — the wide is downstream of the metrics, so
    a metric reading it is a cycle waiting to happen.

Both directions are tested here, plus the negative that matters most: a metric
reading another entity's raw through a CTE must **not** warn.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from mesa_core.evaluate.checks import check_tier_crossing
from mesa_core.project import load_project


RAW_CUSTOMER = """\
SELECT
  base64(from_hex(sha256(CAST(C.c_custkey AS VARCHAR)))) AS ID
  , C.c_name AS CustomerName
  , { 'CustomerKey': C.c_custkey } AS SystemIds
FROM {{ source('demo', 'customer') }} AS C
"""

RAW_ORDER = """\
SELECT
  base64(from_hex(sha256(CAST(O.o_orderkey AS VARCHAR)))) AS ID
  , O.o_totalprice AS TotalPrice
  , { 'OrderKey': O.o_orderkey, 'CustomerKey': O.o_custkey } AS SystemIds
FROM {{ source('demo', 'orders') }} AS O
"""

# The V2 shape: the second entity is read inside a CTE, joined on a system key.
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

# The V1 shape: the second entity is in the terminal FROM.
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


def _project(tmp_path: Path, metrics: dict[str, str],
             views: dict[str, str] | None = None) -> Path:
    models = tmp_path / "models"
    for sub in ("raw_layer", "metric_layer", "view_layer", "wide_layer"):
        (models / sub).mkdir(parents=True)

    (models / "raw_layer" / "raw_customer.sql").write_text(RAW_CUSTOMER)
    (models / "raw_layer" / "raw_order.sql").write_text(RAW_ORDER)

    for name, sql in metrics.items():
        anchor = "Customer" if name.startswith("customer") else "Order"
        d = models / "metric_layer" / f"{anchor}_Metrics"
        d.mkdir(exist_ok=True)
        (d / f"{name}.sql").write_text(sql)

    for name, sql in (views or {}).items():
        (models / "view_layer" / f"{name}.sql").write_text(sql)

    (models / "_sources.yml").write_text(
        "version: 2\nsources:\n  - name: demo\n    tables:\n"
        "      - name: customer\n      - name: orders\n")
    (tmp_path / "dbt_project.yml").write_text(
        "name: 'demo'\nversion: '1.0.0'\nconfig-version: 2\n"
        "model-paths: [\"models\"]\n")
    return tmp_path


def _statuses(results, check_id: str) -> list[str]:
    return [r.status for r in results if r.check_id == check_id]


# ── The branch that was removed ────────────────────────────────────────────

class TestCrossEntityReadIsNoLongerThisChecksBusiness:
    def test_v2_metric_reading_another_entity_through_a_cte_passes(self, tmp_path):
        """The whole point of the change: the sanctioned V2 shape is clean."""
        p = load_project(_project(tmp_path, {"customer_total_order_count": V2_METRIC}))
        results = check_tier_crossing(p)
        assert _statuses(results, "STRUCT-003") == ["pass"]

    def test_v1_metric_reading_another_entity_in_the_terminal_from_passes(self, tmp_path):
        """STRUCT-003 no longer judges this at all — METRIC-001 does.

        This is deliberate and worth pinning: if STRUCT-003 starts warning here
        again, the zoo goes back to 34 warnings on its own reference code.
        """
        p = load_project(_project(tmp_path, {"customer_total_order_count": V1_METRIC}))
        results = check_tier_crossing(p)
        assert _statuses(results, "STRUCT-003") == ["pass"]

    def test_the_why_text_does_not_teach_the_old_doctrine(self, tmp_path):
        """The old message said 'declare it as a link STRUCT first' — the
        doctrine V2 replaced. It must not come back."""
        view = """\
SELECT R.ID AS ID
FROM {{ ref('raw_customer') }} AS R
"""
        p = load_project(_project(
            tmp_path, {"customer_total_order_count": V2_METRIC},
            views={"v_bad": view}))
        results = check_tier_crossing(p)
        warns = [r for r in results if r.status == "warn"]
        assert warns
        text = " ".join(f"{r.message} {r.why} {r.ref}" for r in warns).lower()
        assert "link struct" not in text
        assert "declare it as a link" not in text


# ── What STRUCT-003 still owns ─────────────────────────────────────────────

class TestViewReadingRaw:
    def test_view_reading_a_raw_fires(self, tmp_path):
        view = """\
SELECT R.ID AS ID, R.CustomerName AS CustomerName
FROM {{ ref('raw_customer') }} AS R
"""
        p = load_project(_project(
            tmp_path, {"customer_total_order_count": V2_METRIC},
            views={"v_customer": view}))
        results = check_tier_crossing(p)
        warns = [r for r in results if r.status == "warn"]
        assert warns
        assert "reads raw_customer (raw) directly" in warns[0].message

    def test_view_reading_a_wide_passes(self, tmp_path):
        view = """\
SELECT W.ID AS ID, W.CustomerName AS CustomerName
FROM {{ ref('wide_customer') }} AS W
"""
        p = load_project(_project(
            tmp_path, {"customer_total_order_count": V2_METRIC},
            views={"v_customer": view}))
        results = check_tier_crossing(p)
        assert _statuses(results, "STRUCT-003") == ["pass"]


class TestMetricReadingWide:
    def test_metric_reading_a_wide_fires(self, tmp_path):
        metric = """\
-- METRIC: Bad
-- Owner: X
SELECT W.ID AS ID, W.TotalOrderCount AS TotalOrderCount
FROM {{ ref('wide_customer') }} AS W
"""
        p = load_project(_project(tmp_path, {"customer_bad": metric}))
        results = check_tier_crossing(p)
        warns = [r for r in results if r.status == "warn"]
        assert warns
        assert "reads wide_customer (wide layer)" in warns[0].message

    def test_metric_reading_its_own_raw_passes(self, tmp_path):
        metric = """\
-- METRIC: TotalPrice
-- Owner: X
SELECT Orders.ID AS ID, Orders.TotalPrice AS TotalPrice
FROM {{ ref('raw_order') }} AS Orders
"""
        p = load_project(_project(tmp_path, {"order_total_price": metric}))
        results = check_tier_crossing(p)
        assert _statuses(results, "STRUCT-003") == ["pass"]


# ── Name collision ─────────────────────────────────────────────────────────

class TestNameCollision:
    """`CustomerKey` exists on both raws. STRUCT-003 follows the tier, not the name."""

    def test_a_shared_key_name_does_not_make_a_metric_a_tier_violation(self, tmp_path):
        p = load_project(_project(tmp_path, {"customer_total_order_count": V2_METRIC}))
        results = check_tier_crossing(p)
        assert _statuses(results, "STRUCT-003") == ["pass"]

    def test_a_model_named_like_a_wide_is_judged_by_its_ref_not_its_name(self, tmp_path):
        """A metric reading `raw_customer` is not a wide read, whatever the
        metric is called."""
        metric = """\
-- METRIC: WideCustomerCount
-- Owner: X
SELECT Customer.ID AS ID, 1 AS WideCustomerCount
FROM {{ ref('raw_customer') }} AS Customer
"""
        p = load_project(_project(tmp_path, {"customer_wide_customer_count": metric}))
        results = check_tier_crossing(p)
        assert _statuses(results, "STRUCT-003") == ["pass"]
