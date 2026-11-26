# ------------------------------------------------------------------------
# mesa-core (c) 2026 Mesantic LLC. MIT License (see LICENSE).
# ------------------------------------------------------------------------
"""SPEC_117 S1B — the V2 checks.

Every check gets a golden positive, a golden negative, and a name-collision
test where a shared column name could confuse it. Fixtures are invented.

The severity split is the thing to watch: `warn` for shapes that are wrong and
fixable, `info` (its own status — shown, but excluded from the grade) for the
legitimate exceptions SPEC_117 §2 lists, `n_a` when the check doesn't apply or
had nothing to read.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from mesa_core.evaluate.raw_boundary import (
    check_entity_unconsumed,
    check_metric_join_key_declared,
    check_metric_multi_entity_cte,
    check_metric_scalar_cte,
    check_metric_system_ids_in_output,
    check_metric_terminal_cross_entity,
    check_raw_cross_entity_join,
    check_raw_duplicate_key,
    check_raw_foreign_hash,
    check_raw_foreign_key_component,
    check_raw_inner_join_shared_source,
    check_raw_key_wrapped,
    check_raw_unused_column,
    check_test_column_exists,
    check_view_group_by_no_date,
    check_wide_duplicate_key,
    check_wide_packed_foreign_id,
)
from mesa_core.project import load_project


# ── Fixture builders ────────────────────────────────────────────────────────

RAW_CUSTOMER = """\
SELECT
  base64(from_hex(sha256(CAST(C.c_custkey AS VARCHAR)))) AS ID
  , C.c_custkey AS SourceKey
  , C.c_name AS CustomerName
  , { 'CustomerKey': C.c_custkey } AS SystemIds
FROM {{ source('demo', 'customer') }} AS C
WHERE C.c_custkey IS NOT NULL
"""

RAW_ORDER = """\
SELECT
  base64(from_hex(sha256(CAST(O.o_orderkey AS VARCHAR)))) AS ID
  , O.o_orderkey AS SourceKey
  , O.o_totalprice AS TotalPrice
  , {
      'OrderKey':    O.o_orderkey,
      'CustomerKey': O.o_custkey
    } AS SystemIds
FROM {{ source('demo', 'orders') }} AS O
WHERE O.o_orderkey IS NOT NULL
"""


def _project(tmp_path: Path, metrics: dict[str, str],
             raws: dict[str, str] | None = None,
             views: dict[str, str] | None = None) -> Path:
    """Build a minimal project. `metrics` maps name -> SQL."""
    models = tmp_path / "models"
    (models / "raw_layer").mkdir(parents=True)
    (models / "metric_layer").mkdir(parents=True)
    (models / "view_layer").mkdir(parents=True)
    (models / "wide_layer").mkdir(parents=True)

    raws = raws or {"raw_customer": RAW_CUSTOMER, "raw_order": RAW_ORDER}
    for name, sql in raws.items():
        (models / "raw_layer" / f"{name}.sql").write_text(sql)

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


def _statuses(results, check_id):
    return [r.status for r in results if r.check_id == check_id]


# ── METRIC-001 ─────────────────────────────────────────────────────────────

class TestMetric001TerminalCrossEntity:
    def test_v1_fires(self, tmp_path):
        p = load_project(_project(tmp_path, {"customer_total_order_count": V1_METRIC}))
        results = check_metric_terminal_cross_entity(p)
        assert "warn" in _statuses(results, "METRIC-001")

    def test_v2_passes(self, tmp_path):
        """The whole point: the same metric in V2 shape must not fire."""
        p = load_project(_project(tmp_path, {"customer_total_order_count": V2_METRIC}))
        results = check_metric_terminal_cross_entity(p)
        assert _statuses(results, "METRIC-001") == ["pass"]

    def test_a_filter_in_the_terminal_on_fires(self, tmp_path):
        sql = """\
-- METRIC: IsFromSegment
-- Owner: Sales Team
SELECT Orders.ID, 1 AS IsFromSegment
FROM {{ ref('raw_order') }} AS Orders
LEFT JOIN {{ ref('raw_customer') }} AS Customer
  ON Customer.SystemIds.CustomerKey = Orders.SystemIds.CustomerKey
 AND Customer.CustomerName = 'X'
"""
        p = load_project(_project(tmp_path, {"order_is_from_segment": sql}))
        results = check_metric_terminal_cross_entity(p)
        assert "warn" in _statuses(results, "METRIC-001")

    def test_the_same_filter_inside_a_cte_passes(self, tmp_path):
        sql = """\
-- METRIC: IsFromSegment
-- Owner: Sales Team
WITH SegmentCustomers AS (
  SELECT Customer.SystemIds.CustomerKey AS CustomerKey
  FROM {{ ref('raw_customer') }} AS Customer
  WHERE Customer.CustomerName = 'X'
)
SELECT Orders.ID, 1 AS IsFromSegment
FROM {{ ref('raw_order') }} AS Orders
LEFT JOIN SegmentCustomers
  ON SegmentCustomers.CustomerKey = Orders.SystemIds.CustomerKey
"""
        p = load_project(_project(tmp_path, {"order_is_from_segment": sql}))
        results = check_metric_terminal_cross_entity(p)
        assert _statuses(results, "METRIC-001") == ["pass"]

    def test_own_entity_only_passes(self, tmp_path):
        sql = """\
-- METRIC: TotalPrice
-- Owner: Sales Team
SELECT Orders.ID, Orders.TotalPrice AS TotalPrice
FROM {{ ref('raw_order') }} AS Orders
"""
        p = load_project(_project(tmp_path, {"order_total_price": sql}))
        results = check_metric_terminal_cross_entity(p)
        assert _statuses(results, "METRIC-001") == ["pass"]

    def test_unparseable_reports_info_not_pass(self, tmp_path):
        sql = "-- METRIC: Broken\n-- Owner: X\nSELECT FROM WHERE (("
        p = load_project(_project(tmp_path, {"customer_broken": sql}))
        results = check_metric_terminal_cross_entity(p)
        msgs = [r.message for r in results if r.check_id == "METRIC-001"]
        assert any("couldn't parse" in m for m in msgs)
        # Review R2: an unparsed metric must never earn credit.
        assert _statuses(results, "METRIC-001") == ["info"]

    def test_derived_table_in_the_terminal_fires(self, tmp_path):
        """Review R1: `LEFT JOIN (SELECT ... FROM raw_order ...)` is the same
        read as a join on raw_order, wrapped in parentheses."""
        sql = """\
-- METRIC: IsNew
-- Owner: X
SELECT Customer.ID, COALESCE(O.N, 0) AS IsNew
FROM {{ ref('raw_customer') }} AS Customer
LEFT JOIN (
  SELECT Orders.CustomerID AS CustomerID, COUNT(*) AS N
  FROM {{ ref('raw_order') }} AS Orders
  GROUP BY 1
) AS O ON O.CustomerID = Customer.ID
"""
        p = load_project(_project(tmp_path, {"customer_is_new": sql}))
        results = check_metric_terminal_cross_entity(p)
        assert "warn" in _statuses(results, "METRIC-001")
        assert any("subquery" in r.message for r in results
                   if r.check_id == "METRIC-001")

    def test_scalar_subquery_in_the_select_list_fires(self, tmp_path):
        sql = """\
-- METRIC: LastOrder
-- Owner: X
SELECT Customer.ID,
  (SELECT MAX(Orders.TotalPrice) FROM {{ ref('raw_order') }} AS Orders) AS LastOrder
FROM {{ ref('raw_customer') }} AS Customer
"""
        p = load_project(_project(tmp_path, {"customer_last_order": sql}))
        results = check_metric_terminal_cross_entity(p)
        assert "warn" in _statuses(results, "METRIC-001")

    def test_a_cte_named_like_a_model_is_not_a_subquery_read(self, tmp_path):
        """The V2 shape still passes: the second entity is inside the CTE."""
        p = load_project(_project(tmp_path, {"customer_total_order_count": V2_METRIC}))
        results = check_metric_terminal_cross_entity(p)
        assert _statuses(results, "METRIC-001") == ["pass"]


# ── METRIC-002 ─────────────────────────────────────────────────────────────

class TestMetric002SystemIdsInOutput:
    def test_key_in_output_fires(self, tmp_path):
        sql = """\
-- METRIC: Leak
-- Owner: X
SELECT Customer.ID, Customer.SystemIds.CustomerKey AS CustomerKey
FROM {{ ref('raw_customer') }} AS Customer
"""
        p = load_project(_project(tmp_path, {"customer_leak": sql}))
        results = check_metric_system_ids_in_output(p)
        assert "warn" in _statuses(results, "METRIC-002")

    def test_key_as_join_key_only_passes(self, tmp_path):
        p = load_project(_project(tmp_path, {"customer_total_order_count": V2_METRIC}))
        results = check_metric_system_ids_in_output(p)
        assert _statuses(results, "METRIC-002") == ["pass"]


# ── METRIC-003 ─────────────────────────────────────────────────────────────

class TestMetric003JoinKeyDeclared:
    def test_key_declared_on_both_sides_passes(self, tmp_path):
        p = load_project(_project(tmp_path, {"customer_total_order_count": V2_METRIC}))
        results = check_metric_join_key_declared(p)
        assert _statuses(results, "METRIC-003") == ["pass"]

    def test_key_missing_from_the_anchor_fires(self, tmp_path):
        """The anchor carries CustomerKey but the join names a key it lacks."""
        sql = """\
-- METRIC: Bad
-- Owner: X
WITH Other AS (
  SELECT Orders.SystemIds.OrderKey AS OrderKey, COUNT(*) AS N
  FROM {{ ref('raw_order') }} AS Orders
  GROUP BY 1
)
SELECT Customer.ID, Other.N AS N
FROM {{ ref('raw_customer') }} AS Customer
LEFT JOIN Other
  ON Other.OrderKey = Customer.SystemIds.OrderKey
"""
        p = load_project(_project(tmp_path, {"customer_bad": sql}))
        results = check_metric_join_key_declared(p)
        assert "warn" in _statuses(results, "METRIC-003")

    def test_key_missing_from_the_referenced_entity_fires(self, tmp_path):
        """Review R5 / spec C1: the CTE reads a key the other raw never carries."""
        order_without_customer_key = """\
SELECT
  base64(from_hex(sha256(CAST(O.o_orderkey AS VARCHAR)))) AS ID
  , { 'OrderKey': O.o_orderkey } AS SystemIds
FROM {{ source('demo', 'orders') }} AS O
"""
        p = load_project(_project(
            tmp_path, {"customer_total_order_count": V2_METRIC},
            raws={"raw_customer": RAW_CUSTOMER,
                  "raw_order": order_without_customer_key}))
        results = check_metric_join_key_declared(p)
        warns = [r for r in results
                 if r.check_id == "METRIC-003" and r.status == "warn"]
        assert warns and "doesn't declare" in warns[0].message

    def test_v1_metric_with_no_system_key_is_n_a_not_pass(self, tmp_path):
        """Review R5: zero keys compared is 'nothing to check', not 'all clean'."""
        p = load_project(_project(tmp_path, {"customer_total_order_count": V1_METRIC}))
        results = check_metric_join_key_declared(p)
        assert _statuses(results, "METRIC-003") == ["n_a"]


# ── METRIC-004 / METRIC-005 ────────────────────────────────────────────────

class TestMetric004MultiEntityCte:
    def test_multi_entity_cte_is_info_not_warn(self, tmp_path):
        sql = """\
-- METRIC: ReturnRate
-- Owner: X
WITH LineStats AS (
  SELECT
    Orders.SystemIds.CustomerKey AS CustomerKey
    , COUNT(LineItem.ID) AS LineCount
  FROM {{ ref('raw_order') }} AS Orders
  JOIN {{ ref('raw_lineitem') }} AS LineItem
    ON LineItem.SystemIds.OrderKey = Orders.SystemIds.OrderKey
  GROUP BY 1
)
SELECT Customer.ID, LineStats.LineCount AS N
FROM {{ ref('raw_customer') }} AS Customer
LEFT JOIN LineStats
  ON LineStats.CustomerKey = Customer.SystemIds.CustomerKey
"""
        raws = {
            "raw_customer": RAW_CUSTOMER,
            "raw_order": RAW_ORDER,
            "raw_lineitem": """\
SELECT
  base64(from_hex(sha256(CAST(L.l_orderkey AS VARCHAR)))) AS ID
  , { 'OrderKey': L.l_orderkey } AS SystemIds
FROM {{ source('demo', 'lineitem') }} AS L
""",
        }
        p = load_project(_project(tmp_path, {"customer_return_rate": sql}, raws=raws))
        results = check_metric_multi_entity_cte(p)
        # info is its own status — shown, and it must not cost the grade.
        assert _statuses(results, "METRIC-004") == ["info"]
        assert any("multi-hop" in (r.why or "") for r in results
                   if r.check_id == "METRIC-004")

    def test_no_multi_entity_cte_is_n_a(self, tmp_path):
        p = load_project(_project(tmp_path, {"customer_total_order_count": V2_METRIC}))
        results = check_metric_multi_entity_cte(p)
        assert _statuses(results, "METRIC-004") == ["n_a"]


class TestMetric005ScalarCte:
    def test_scalar_cte_is_info_not_warn(self, tmp_path):
        sql = """\
-- METRIC: DaysSinceLastOrder
-- Owner: X
WITH LastOrder AS (
  SELECT Orders.SystemIds.CustomerKey AS CustomerKey
       , MAX(Orders.TotalPrice) AS LastValue
  FROM {{ ref('raw_order') }} AS Orders
  GROUP BY 1
)
, AsOf AS (
  SELECT MAX(TotalPrice) AS AsOfValue
  FROM {{ ref('raw_order') }}
)
SELECT Customer.ID, LastOrder.LastValue - AsOf.AsOfValue AS D
FROM {{ ref('raw_customer') }} AS Customer
LEFT JOIN LastOrder
  ON LastOrder.CustomerKey = Customer.SystemIds.CustomerKey
CROSS JOIN AsOf
"""
        p = load_project(_project(tmp_path, {"customer_days_since_last_order": sql}))
        results = check_metric_scalar_cte(p)
        assert _statuses(results, "METRIC-005") == ["info"]
        assert any("global scalar" in (r.why or "") for r in results
                   if r.check_id == "METRIC-005")

    def test_no_scalar_cte_is_n_a(self, tmp_path):
        p = load_project(_project(tmp_path, {"customer_total_order_count": V2_METRIC}))
        results = check_metric_scalar_cte(p)
        assert _statuses(results, "METRIC-005") == ["n_a"]


# ── STRUCT-005 / STRUCT-008 ────────────────────────────────────────────────

class TestStruct005CrossEntityJoin:
    def test_raw_joining_another_entity_fires(self, tmp_path):
        bad_raw = """\
SELECT
  base64(from_hex(sha256(CAST(O.o_orderkey AS VARCHAR)))) AS ID
  , C.CustomerName AS CustomerName
FROM {{ source('demo', 'orders') }} AS O
LEFT JOIN {{ ref('raw_customer') }} AS C
  ON O.o_custkey = C.SystemIds.CustomerKey
"""
        p = load_project(_project(
            tmp_path, {"order_total_price": "-- METRIC: X\n-- Owner: Y\n"
                       "SELECT Orders.ID, 1 AS X FROM {{ ref('raw_order') }} AS Orders"},
            raws={"raw_customer": RAW_CUSTOMER, "raw_order": bad_raw}))
        results = check_raw_cross_entity_join(p)
        assert "warn" in _statuses(results, "STRUCT-005")

    def test_clean_raws_pass(self, tmp_path):
        p = load_project(_project(tmp_path, {"customer_total_order_count": V2_METRIC}))
        results = check_raw_cross_entity_join(p)
        assert _statuses(results, "STRUCT-005") == ["pass"]


class TestStruct008ForeignHash:
    def test_second_hash_fires(self, tmp_path):
        bad_raw = """\
SELECT
  base64(from_hex(sha256(CAST(O.o_orderkey AS VARCHAR)))) AS ID
  , base64(from_hex(sha256(CAST(O.o_custkey AS VARCHAR)))) AS CustomerID
  , { 'OrderKey': O.o_orderkey } AS SystemIds
FROM {{ source('demo', 'orders') }} AS O
"""
        p = load_project(_project(
            tmp_path, {"order_total_price": "-- METRIC: X\n-- Owner: Y\n"
                       "SELECT Orders.ID, 1 AS X FROM {{ ref('raw_order') }} AS Orders"},
            raws={"raw_customer": RAW_CUSTOMER, "raw_order": bad_raw}))
        results = check_raw_foreign_hash(p)
        assert "info" in _statuses(results, "STRUCT-008")

    def test_single_hash_passes(self, tmp_path):
        p = load_project(_project(tmp_path, {"customer_total_order_count": V2_METRIC}))
        results = check_raw_foreign_hash(p)
        assert _statuses(results, "STRUCT-008") == ["pass"]

    def test_legacy_link_carrier_is_reported_at_info(self, tmp_path):
        """SPEC_117 S1B: a struct whose only key is ID and whose value is a
        hash is a legacy hashed link. The verifier skips it by design (the
        alias is the identity column), so the scorecard has to name it."""
        legacy = """\
SELECT
  base64(from_hex(sha256(CAST(O.o_orderkey AS VARCHAR)))) AS ID
  , { 'OrderKey': O.o_orderkey } AS SystemIds
  , OBJECT_CONSTRUCT_KEEP_NULL(
      'ID', base64(from_hex(sha256(CAST(O.o_custkey AS VARCHAR))))
    ) AS Customer
FROM {{ source('demo', 'orders') }} AS O
"""
        p = load_project(_project(
            tmp_path, {"order_total_price": "-- METRIC: X\n-- Owner: Y\n"
                       "SELECT Orders.ID, 1 AS X FROM {{ ref('raw_order') }} AS Orders"},
            raws={"raw_customer": RAW_CUSTOMER, "raw_order": legacy}))
        results = check_raw_foreign_hash(p)
        infos = [r for r in results if r.status == "info"]
        assert infos, "the legacy hashed link must be reported"
        assert "legacy hashed link" in infos[0].message
        assert "Customer" in infos[0].message

    def test_a_plain_id_passthrough_is_not_a_legacy_link(self, tmp_path):
        """`OBJECT_CONSTRUCT_KEEP_NULL('ID', X.ID)` carries a key, it does not
        hash one — so it is not a legacy hashed link."""
        passthrough = """\
SELECT
  base64(from_hex(sha256(CAST(O.o_orderkey AS VARCHAR)))) AS ID
  , { 'OrderKey': O.o_orderkey } AS SystemIds
  , OBJECT_CONSTRUCT_KEEP_NULL('ID', O.o_custkey) AS Customer
FROM {{ source('demo', 'orders') }} AS O
"""
        p = load_project(_project(
            tmp_path, {"order_total_price": "-- METRIC: X\n-- Owner: Y\n"
                       "SELECT Orders.ID, 1 AS X FROM {{ ref('raw_order') }} AS Orders"},
            raws={"raw_customer": RAW_CUSTOMER, "raw_order": passthrough}))
        results = check_raw_foreign_hash(p)
        assert _statuses(results, "STRUCT-008") == ["pass"]


# ── STRUCT-009 / STRUCT-010 / STRUCT-011 ───────────────────────────────────

class TestStruct009DuplicateKey:
    def test_key_carried_twice_fires(self, tmp_path):
        dup_raw = """\
SELECT
  base64(from_hex(sha256(CAST(O.o_orderkey AS VARCHAR)))) AS ID
  , { 'CustomerKey': O.o_custkey } AS SystemIds
  , O.o_custkey AS CustomerKey
FROM {{ source('demo', 'orders') }} AS O
"""
        p = load_project(_project(
            tmp_path, {"order_total_price": "-- METRIC: X\n-- Owner: Y\n"
                       "SELECT Orders.ID, 1 AS X FROM {{ ref('raw_order') }} AS Orders"},
            raws={"raw_customer": RAW_CUSTOMER, "raw_order": dup_raw}))
        results = check_raw_duplicate_key(p)
        assert "warn" in _statuses(results, "STRUCT-009")

    def test_key_carried_once_passes(self, tmp_path):
        p = load_project(_project(tmp_path, {"customer_total_order_count": V2_METRIC}))
        results = check_raw_duplicate_key(p)
        assert _statuses(results, "STRUCT-009") == ["pass"]

    def test_component_of_the_own_composite_id_is_info_not_warn(self, tmp_path):
        """A part of the entity's own natural key is carried flat because the
        ID hash is built from it. That is not a foreign link, so it is info.
        This is the zoo's `raw_lineitem` shape (LineNumber)."""
        composite = """\
SELECT
  base64(from_hex(sha256(CAST(O.o_orderkey AS VARCHAR) || '-' || CAST(O.o_linenumber AS VARCHAR)))) AS ID
  , O.o_linenumber AS LineNumber
  , { 'OrderKey': O.o_orderkey, 'LineNumber': O.o_linenumber } AS SystemIds
FROM {{ source('demo', 'orders') }} AS O
"""
        p = load_project(_project(
            tmp_path, {"order_total_price": "-- METRIC: X\n-- Owner: Y\n"
                       "SELECT Orders.ID, 1 AS X FROM {{ ref('raw_order') }} AS Orders"},
            raws={"raw_customer": RAW_CUSTOMER, "raw_order": composite}))
        results = check_raw_duplicate_key(p)
        statuses = _statuses(results, "STRUCT-009")
        assert "warn" not in statuses, statuses
        assert "info" in statuses
        assert any("composite ID" in r.message for r in results
                   if r.check_id == "STRUCT-009")

    def test_a_foreign_key_duplicate_still_warns_alongside_an_own_key(self, tmp_path):
        """Both shapes in one raw: the own-key part is info, the foreign key is
        still a warn. One must not mask the other."""
        mixed = """\
SELECT
  base64(from_hex(sha256(CAST(O.o_orderkey AS VARCHAR) || '-' || CAST(O.o_linenumber AS VARCHAR)))) AS ID
  , O.o_linenumber AS LineNumber
  , O.o_custkey AS CustomerKey
  , { 'OrderKey': O.o_orderkey, 'LineNumber': O.o_linenumber,
      'CustomerKey': O.o_custkey } AS SystemIds
FROM {{ source('demo', 'orders') }} AS O
"""
        p = load_project(_project(
            tmp_path, {"order_total_price": "-- METRIC: X\n-- Owner: Y\n"
                       "SELECT Orders.ID, 1 AS X FROM {{ ref('raw_order') }} AS Orders"},
            raws={"raw_customer": RAW_CUSTOMER, "raw_order": mixed}))
        results = check_raw_duplicate_key(p)
        warns = [r for r in results if r.status == "warn"]
        infos = [r for r in results if r.status == "info"]
        assert warns and "CustomerKey" in warns[0].message
        assert infos and "LineNumber" in infos[0].message


class TestStruct010WrappedKey:
    def test_wrapped_key_fires(self, tmp_path):
        wrapped = """\
SELECT
  base64(from_hex(sha256(CAST(O.o_orderkey AS VARCHAR)))) AS ID
  , { 'CustomerKey': UPPER(O.o_custkey) } AS SystemIds
FROM {{ source('demo', 'orders') }} AS O
"""
        p = load_project(_project(
            tmp_path, {"order_total_price": "-- METRIC: X\n-- Owner: Y\n"
                       "SELECT Orders.ID, 1 AS X FROM {{ ref('raw_order') }} AS Orders"},
            raws={"raw_customer": RAW_CUSTOMER, "raw_order": wrapped}))
        results = check_raw_key_wrapped(p)
        assert "warn" in _statuses(results, "STRUCT-010")

    def test_bare_key_passes(self, tmp_path):
        p = load_project(_project(tmp_path, {"customer_total_order_count": V2_METRIC}))
        results = check_raw_key_wrapped(p)
        assert _statuses(results, "STRUCT-010") == ["pass"]


class TestStruct011InnerJoin:
    def test_inner_join_fires(self, tmp_path):
        inner = """\
SELECT
  base64(from_hex(sha256(CAST(O.o_orderkey AS VARCHAR)))) AS ID
  , { 'OrderKey': O.o_orderkey } AS SystemIds
FROM {{ source('demo', 'orders') }} AS O
INNER JOIN {{ source('demo', 'customer') }} AS C
  ON C.c_custkey = O.o_custkey
"""
        p = load_project(_project(
            tmp_path, {"order_total_price": "-- METRIC: X\n-- Owner: Y\n"
                       "SELECT Orders.ID, 1 AS X FROM {{ ref('raw_order') }} AS Orders"},
            raws={"raw_customer": RAW_CUSTOMER, "raw_order": inner}))
        results = check_raw_inner_join_shared_source(p)
        assert "warn" in _statuses(results, "STRUCT-011")

    def test_left_join_passes(self, tmp_path):
        p = load_project(_project(tmp_path, {"customer_total_order_count": V2_METRIC}))
        results = check_raw_inner_join_shared_source(p)
        assert _statuses(results, "STRUCT-011") == ["pass"]


# ── VIEW-001 ───────────────────────────────────────────────────────────────

class TestView001GroupByNoDate:
    def test_group_by_without_date_fires(self, tmp_path):
        view = """\
SELECT W.CustomerName AS CustomerName, COUNT(*) AS N
FROM {{ ref('wide_customer') }} AS W
GROUP BY W.CustomerName
"""
        p = load_project(_project(
            tmp_path, {"customer_total_order_count": V2_METRIC},
            views={"v_customer_summary": view}))
        results = check_view_group_by_no_date(p)
        assert any("GROUP BY" in r.message for r in results
                   if r.check_id == "VIEW-001")
        assert _statuses(results, "VIEW-001") == ["info"]

    @pytest.mark.parametrize("predicate", [
        "W.LoadedAt >= '2026-01-01'",      # review R4: CamelCase timestamp
        "W.order_date >= '2026-01-01'",
        "W.fiscal_year = 2026",
        "W.x >= DATEADD(day, -7, CURRENT_DATE)",
    ])
    def test_group_by_with_date_passes(self, tmp_path, predicate):
        view = f"""\
SELECT W.CustomerName AS CustomerName, COUNT(*) AS N
FROM {{{{ ref('wide_customer') }}}} AS W
WHERE {predicate}
GROUP BY W.CustomerName
"""
        p = load_project(_project(
            tmp_path, {"customer_total_order_count": V2_METRIC},
            views={"v_customer_summary": view}))
        results = check_view_group_by_no_date(p)
        # `pass`, not `info` — a fired check is now distinguishable from a clean one.
        assert _statuses(results, "VIEW-001") == ["pass"]

    @pytest.mark.parametrize("predicate", [
        "W.day_count > 3",                  # 'day' is not the last word
        "W.candidate = 'x'",                # 'date' is inside another word
        "W.CustomerName = 'date'",          # a quoted word is not a column
    ])
    def test_non_date_filter_still_fires(self, tmp_path, predicate):
        view = f"""\
SELECT W.CustomerName AS CustomerName, COUNT(*) AS N
FROM {{{{ ref('wide_customer') }}}} AS W
WHERE {predicate}
GROUP BY W.CustomerName
"""
        p = load_project(_project(
            tmp_path, {"customer_total_order_count": V2_METRIC},
            views={"v_customer_summary": view}))
        results = check_view_group_by_no_date(p)
        assert _statuses(results, "VIEW-001") == ["info"]


# ── TEST-001 ───────────────────────────────────────────────────────────

def _write_schema(root: Path, body: str) -> None:
    (root / "models" / "schema.yml").write_text(body)


class TestTest001SidecarColumns:
    def test_no_sidecar_is_n_a_not_pass(self, tmp_path):
        """Review R3: nothing to compare is not 'every column exists'."""
        p = load_project(_project(tmp_path, {"customer_total_order_count": V2_METRIC}))
        results = check_test_column_exists(p)
        assert _statuses(results, "TEST-001") == ["n_a"]

    def test_stale_declared_column_fires(self, tmp_path):
        root = _project(tmp_path, {"customer_total_order_count": V2_METRIC})
        _write_schema(root, """\
version: 2
models:
  - name: raw_customer
    columns:
      - name: customer_id
      - name: CustomerName
""")
        results = check_test_column_exists(load_project(root))
        warns = [r for r in results if r.status == "warn"]
        assert [r.check_id for r in warns] == ["TEST-001"]
        assert "customer_id" in warns[0].message

    def test_declared_columns_that_exist_pass(self, tmp_path):
        root = _project(tmp_path, {"customer_total_order_count": V2_METRIC})
        _write_schema(root, """\
version: 2
models:
  - name: raw_customer
    columns:
      - name: id
      - name: CustomerName
""")
        results = check_test_column_exists(load_project(root))
        assert _statuses(results, "TEST-001") == ["pass"]


# ── STRUCT-006: an entity nothing consumes ─────────────────────────────

class TestStruct006UnconsumedEntity:
    def test_entity_with_no_consumer_fires(self, tmp_path):
        orphan = """\
SELECT
  base64(from_hex(sha256(CAST(P.p_partkey AS VARCHAR)))) AS ID
  , P.p_name AS PartName
  , { 'PartKey': P.p_partkey } AS SystemIds
FROM {{ source('demo', 'part') }} AS P
"""
        p = load_project(_project(
            tmp_path, {"customer_total_order_count": V2_METRIC},
            raws={"raw_customer": RAW_CUSTOMER, "raw_order": RAW_ORDER,
                  "raw_part": orphan}))
        results = check_entity_unconsumed(p)
        warns = [r for r in results if r.status == "warn"]
        assert [r.entity_name for r in warns] == ["Part"]

    def test_entity_with_a_metric_passes(self, tmp_path):
        p = load_project(_project(tmp_path, {"customer_total_order_count": V2_METRIC}))
        results = check_entity_unconsumed(p)
        assert _statuses(results, "STRUCT-006") == ["pass"]

    def test_entity_read_only_by_a_view_passes(self, tmp_path):
        """A view reading the raw is a real consumer — the wide is not."""
        view = """\
SELECT W.CustomerName AS CustomerName
FROM {{ ref('wide_customer') }} AS W
"""
        p = load_project(_project(
            tmp_path, {"customer_total_order_count": V2_METRIC},
            views={"v_customer_bi": view}))
        results = check_entity_unconsumed(p)
        assert _statuses(results, "STRUCT-006") == ["pass"]


# ── STRUCT-007: a raw column nothing names ─────────────────────────────

class TestStruct007UnusedColumn:
    def test_unused_column_is_info_not_warn(self, tmp_path):
        raw = """\
SELECT
  base64(from_hex(sha256(CAST(C.c_custkey AS VARCHAR)))) AS ID
  , C.c_name AS CustomerName
  , C.c_comment AS NeverRead
  , { 'CustomerKey': C.c_custkey } AS SystemIds
FROM {{ source('demo', 'customer') }} AS C
"""
        p = load_project(_project(
            tmp_path, {"customer_total_order_count": V2_METRIC},
            raws={"raw_customer": raw, "raw_order": RAW_ORDER}))
        results = check_raw_unused_column(p)
        infos = [r for r in results if r.status == "info"]
        assert any("NeverRead" in r.message for r in infos)
        # info, never warn — a raw may legitimately carry a column for later.
        assert "warn" not in _statuses(results, "STRUCT-007")

    def test_struct_container_is_not_a_column(self, tmp_path):
        """`Contact` is a container; its members are the columns."""
        raw = """\
SELECT
  base64(from_hex(sha256(CAST(C.c_custkey AS VARCHAR)))) AS ID
  , C.c_name AS CustomerName
  , { 'Phone': C.c_phone } AS Contact
  , { 'CustomerKey': C.c_custkey } AS SystemIds
FROM {{ source('demo', 'customer') }} AS C
"""
        p = load_project(_project(
            tmp_path, {"customer_total_order_count": V2_METRIC},
            raws={"raw_customer": raw, "raw_order": RAW_ORDER}))
        results = check_raw_unused_column(p)
        assert not any("Contact" in r.message for r in results)

    def test_yml_declared_column_counts_as_named(self, tmp_path):
        raw = """\
SELECT
  base64(from_hex(sha256(CAST(C.c_custkey AS VARCHAR)))) AS ID
  , C.c_comment AS Comment
  , { 'CustomerKey': C.c_custkey } AS SystemIds
FROM {{ source('demo', 'customer') }} AS C
"""
        root = _project(
            tmp_path, {"customer_total_order_count": V2_METRIC},
            raws={"raw_customer": raw, "raw_order": RAW_ORDER})
        _write_schema(root, """\
version: 2
models:
  - name: raw_customer
    columns:
      - name: Comment
""")
        results = check_raw_unused_column(load_project(root))
        assert not any("Comment" in r.message for r in results)

    def test_every_column_named_passes(self, tmp_path):
        """Both raws' columns are named by the metric or exempt."""
        raw_customer = """\
SELECT
  base64(from_hex(sha256(CAST(C.c_custkey AS VARCHAR)))) AS ID
  , { 'CustomerKey': C.c_custkey } AS SystemIds
FROM {{ source('demo', 'customer') }} AS C
"""
        raw_order = """\
SELECT
  base64(from_hex(sha256(CAST(O.o_orderkey AS VARCHAR)))) AS ID
  , O.o_totalprice AS TotalPrice
  , { 'OrderKey': O.o_orderkey, 'CustomerKey': O.o_custkey } AS SystemIds
FROM {{ source('demo', 'orders') }} AS O
"""
        metric = """\
-- METRIC: TotalOrderCount
-- Owner: Sales Team
WITH OrderByCustomer AS (
  SELECT
    Orders.SystemIds.CustomerKey AS CustomerKey
    , COUNT(DISTINCT Orders.ID) AS TotalOrderCount
    , SUM(Orders.TotalPrice) AS TotalPrice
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
        p = load_project(_project(
            tmp_path, {"customer_total_order_count": metric},
            raws={"raw_customer": raw_customer, "raw_order": raw_order}))
        results = check_raw_unused_column(p)
        assert _statuses(results, "STRUCT-007") == ["pass"]


# ── STRUCT-012: not built, and it says so ──────────────────────────────

def test_struct_012_is_n_a_with_a_reason(tmp_path):
    p = load_project(_project(tmp_path, {"customer_total_order_count": V2_METRIC}))
    results = check_raw_foreign_key_component(p)
    assert _statuses(results, "STRUCT-012") == ["n_a"]
    assert "not built" in results[0].message


# ── WIDE-001 / WIDE-002 ────────────────────────────────────────────────

def _write_wide(root: Path, name: str, sql: str) -> None:
    (root / "models" / "wide_layer" / f"{name}.sql").write_text(sql)


class TestWide001DuplicateKey:
    def test_two_system_ids_structs_fire(self, tmp_path):
        root = _project(tmp_path, {"customer_total_order_count": V2_METRIC})
        _write_wide(root, "wide_order", """\
SELECT
  Orders.*
  , Customers.*
FROM {{ ref('raw_order') }} AS Orders
JOIN {{ ref('raw_customer') }} AS Customers
  ON Orders.SystemIds.CustomerKey = Customers.SystemIds.CustomerKey
""")
        results = check_wide_duplicate_key(load_project(root))
        assert _statuses(results, "WIDE-001") == ["info"]

    def test_one_struct_passes(self, tmp_path):
        root = _project(tmp_path, {"customer_total_order_count": V2_METRIC})
        _write_wide(root, "wide_order", """\
SELECT
  Orders.*
  , OrderMetrics.* EXCLUDE (ID)
FROM {{ ref('raw_order') }} AS Orders
JOIN {{ ref('order_metrics') }} AS OrderMetrics
  ON Orders.ID = OrderMetrics.ID
""")
        results = check_wide_duplicate_key(load_project(root))
        assert _statuses(results, "WIDE-001") == ["pass"]

    def test_no_wide_layer_is_n_a(self, tmp_path):
        p = load_project(_project(tmp_path, {"customer_total_order_count": V2_METRIC}))
        results = check_wide_duplicate_key(p)
        assert _statuses(results, "WIDE-001") == ["n_a"]


class TestWide002PackedForeignId:
    def test_packed_foreign_id_fires(self, tmp_path):
        """`Orders.*` on a raw that still outputs CustomerID — the V1 shape."""
        v1_order = """\
SELECT
  base64(from_hex(sha256(CAST(O.o_orderkey AS VARCHAR)))) AS ID
  , O.o_totalprice AS TotalPrice
  , base64(from_hex(sha256(CAST(O.o_custkey AS VARCHAR)))) AS CustomerID
  , { 'OrderKey': O.o_orderkey, 'CustomerKey': O.o_custkey } AS SystemIds
FROM {{ source('demo', 'orders') }} AS O
"""
        root = _project(
            tmp_path, {"customer_total_order_count": V2_METRIC},
            raws={"raw_customer": RAW_CUSTOMER, "raw_order": v1_order})
        _write_wide(root, "wide_order", """\
SELECT
  Orders.*
  , OrderMetrics.* EXCLUDE (ID)
FROM {{ ref('raw_order') }} AS Orders
JOIN {{ ref('order_metrics') }} AS OrderMetrics
  ON Orders.ID = OrderMetrics.ID
""")
        results = check_wide_packed_foreign_id(load_project(root))
        warns = [r for r in results if r.status == "warn"]
        assert warns and "CustomerID" in warns[0].message

    def test_own_id_is_not_a_foreign_id(self, tmp_path):
        """`OrderID` on the Order wide is the entity's own ID, not a link."""
        root = _project(tmp_path, {"customer_total_order_count": V2_METRIC})
        _write_wide(root, "wide_order", """\
SELECT
  Orders.ID AS OrderID
  , OrderMetrics.TotalOrderCount AS TotalOrderCount
FROM {{ ref('raw_order') }} AS Orders
JOIN {{ ref('order_metrics') }} AS OrderMetrics
  ON Orders.ID = OrderMetrics.ID
""")
        results = check_wide_packed_foreign_id(load_project(root))
        assert _statuses(results, "WIDE-002") == ["pass"]

    def test_no_wide_layer_is_n_a(self, tmp_path):
        p = load_project(_project(tmp_path, {"customer_total_order_count": V2_METRIC}))
        results = check_wide_packed_foreign_id(p)
        assert _statuses(results, "WIDE-002") == ["n_a"]


# ── Scoring: info must not move the grade ───────────────────────────────

def test_info_is_excluded_from_the_grade():
    from mesa_core.evaluate.framework import CheckResult, percent_for
    base = [CheckResult("A-1", None, "pass", 1.0, "ok"),
            CheckResult("A-2", None, "warn", 1.0, "meh")]
    with_info = base + [CheckResult("A-3", None, "info", 1.0, "fyi")]
    assert percent_for(with_info) == percent_for(base) == 75.0


# ── Name collision ─────────────────────────────────────────────────────────

class TestNameCollision:
    """`CustomerKey` exists on both raws. The checks follow the relation."""

    def test_shared_key_name_does_not_fire_metric_001(self, tmp_path):
        p = load_project(_project(tmp_path, {"customer_total_order_count": V2_METRIC}))
        results = check_metric_terminal_cross_entity(p)
        assert _statuses(results, "METRIC-001") == ["pass"]

    def test_shared_key_name_does_not_fire_metric_003(self, tmp_path):
        p = load_project(_project(tmp_path, {"customer_total_order_count": V2_METRIC}))
        results = check_metric_join_key_declared(p)
        assert _statuses(results, "METRIC-003") == ["pass"]

    def test_shared_key_name_does_not_fire_struct_006(self, tmp_path):
        p = load_project(_project(tmp_path, {"customer_total_order_count": V2_METRIC}))
        results = check_entity_unconsumed(p)
        assert _statuses(results, "STRUCT-006") == ["pass"]

    def test_shared_key_name_does_not_fire_struct_007(self, tmp_path):
        p = load_project(_project(tmp_path, {"customer_total_order_count": V2_METRIC}))
        results = check_raw_unused_column(p)
        assert "warn" not in _statuses(results, "STRUCT-007")

    def test_shared_key_name_does_not_fire_struct_011(self, tmp_path):
        p = load_project(_project(tmp_path, {"customer_total_order_count": V2_METRIC}))
        results = check_raw_inner_join_shared_source(p)
        assert _statuses(results, "STRUCT-011") == ["pass"]

    def test_shared_key_name_does_not_fire_wide_001(self, tmp_path):
        root = _project(tmp_path, {"customer_total_order_count": V2_METRIC})
        _write_wide(root, "wide_order", """\
SELECT
  Orders.*
  , OrderMetrics.* EXCLUDE (ID)
FROM {{ ref('raw_order') }} AS Orders
JOIN {{ ref('order_metrics') }} AS OrderMetrics
  ON Orders.ID = OrderMetrics.ID
""")
        results = check_wide_duplicate_key(load_project(root))
        assert _statuses(results, "WIDE-001") == ["pass"]

    def test_shared_key_name_does_not_fire_wide_002_when_not_packed(self, tmp_path):
        root = _project(tmp_path, {"customer_total_order_count": V2_METRIC})
        _write_wide(root, "wide_order", """\
SELECT
  Orders.ID AS OrderID
  , OrderMetrics.TotalOrderCount AS TotalOrderCount
FROM {{ ref('raw_order') }} AS Orders
JOIN {{ ref('order_metrics') }} AS OrderMetrics
  ON Orders.ID = OrderMetrics.ID
""")
        results = check_wide_packed_foreign_id(load_project(root))
        assert _statuses(results, "WIDE-002") == ["pass"]


# ── Name collision, part two ───────────────────────────────────────────────
#
# The class above proves the *clean* project stays clean. That is necessary but
# not sufficient: a check that matched on a column name would also pass there,
# because nothing is wrong. Each test below puts the shared name in a shape the
# check must judge, so the assertion is about lineage rather than about silence.

class TestNameCollisionUnderLoad:
    """`CustomerKey` exists on both raws. Each check must follow the relation."""

    def test_struct_005_ignores_a_source_table_named_like_an_entity(self, tmp_path):
        """A raw joining its OWN source table called `customer` is enrichment,
        not a cross-entity read — even though `Customer` is a loaded entity."""
        raw = """\
SELECT
  base64(from_hex(sha256(CAST(O.o_orderkey AS VARCHAR)))) AS ID
  , C.c_name AS CustomerName
  , { 'OrderKey': O.o_orderkey } AS SystemIds
FROM {{ source('demo', 'orders') }} AS O
LEFT JOIN {{ source('demo', 'customer') }} AS C
  ON C.c_custkey = O.o_custkey
"""
        p = load_project(_project(
            tmp_path, {"order_total_price": "-- METRIC: X\n-- Owner: Y\n"
                       "SELECT Orders.ID, 1 AS X FROM {{ ref('raw_order') }} AS Orders"},
            raws={"raw_customer": RAW_CUSTOMER, "raw_order": raw}))
        results = check_raw_cross_entity_join(p)
        assert _statuses(results, "STRUCT-005") == ["pass"]

    def test_struct_005_still_fires_when_the_ref_name_collides(self, tmp_path):
        """The negative of the test above: a `ref()` to the other entity's raw
        is a finding, and the shared key name doesn't hide it."""
        raw = """\
SELECT
  base64(from_hex(sha256(CAST(O.o_orderkey AS VARCHAR)))) AS ID
  , Customer.CustomerName AS CustomerName
  , { 'OrderKey': O.o_orderkey } AS SystemIds
FROM {{ source('demo', 'orders') }} AS O
LEFT JOIN {{ ref('raw_customer') }} AS Customer
  ON O.o_custkey = Customer.SystemIds.CustomerKey
"""
        p = load_project(_project(
            tmp_path, {"order_total_price": "-- METRIC: X\n-- Owner: Y\n"
                       "SELECT Orders.ID, 1 AS X FROM {{ ref('raw_order') }} AS Orders"},
            raws={"raw_customer": RAW_CUSTOMER, "raw_order": raw}))
        results = check_raw_cross_entity_join(p)
        assert "warn" in _statuses(results, "STRUCT-005")

    def test_struct_008_does_not_treat_the_own_id_hash_as_foreign(self, tmp_path):
        """`CustomerKey` in SystemIds is a carried key, not a hash. Only the
        entity's own ID is hashed, so nothing fires."""
        p = load_project(_project(tmp_path, {"customer_total_order_count": V2_METRIC}))
        results = check_raw_foreign_hash(p)
        assert _statuses(results, "STRUCT-008") == ["pass"]

    def test_struct_009_compares_expressions_not_names(self, tmp_path):
        """A flat column *named* like a SystemIds member but holding a different
        expression is not a duplicate."""
        raw = """\
SELECT
  base64(from_hex(sha256(CAST(O.o_orderkey AS VARCHAR)))) AS ID
  , { 'CustomerKey': O.o_custkey } AS SystemIds
  , O.o_clerk AS CustomerKey
FROM {{ source('demo', 'orders') }} AS O
"""
        p = load_project(_project(
            tmp_path, {"order_total_price": "-- METRIC: X\n-- Owner: Y\n"
                       "SELECT Orders.ID, 1 AS X FROM {{ ref('raw_order') }} AS Orders"},
            raws={"raw_customer": RAW_CUSTOMER, "raw_order": raw}))
        results = check_raw_duplicate_key(p)
        assert _statuses(results, "STRUCT-009") == ["pass"]

    def test_struct_010_ignores_a_wrapper_outside_system_ids(self, tmp_path):
        """`UPPER(...)` on a business column is fine. Only a SystemIds member
        wrapped in a function is a finding."""
        raw = """\
SELECT
  base64(from_hex(sha256(CAST(O.o_orderkey AS VARCHAR)))) AS ID
  , UPPER(O.o_clerk) AS ClerkName
  , { 'CustomerKey': O.o_custkey } AS SystemIds
FROM {{ source('demo', 'orders') }} AS O
"""
        p = load_project(_project(
            tmp_path, {"order_total_price": "-- METRIC: X\n-- Owner: Y\n"
                       "SELECT Orders.ID, 1 AS X FROM {{ ref('raw_order') }} AS Orders"},
            raws={"raw_customer": RAW_CUSTOMER, "raw_order": raw}))
        results = check_raw_key_wrapped(p)
        assert _statuses(results, "STRUCT-010") == ["pass"]

    def test_metric_002_ignores_a_business_column_named_like_a_key(self, tmp_path):
        """A flat `CustomerKey` output is not a `SystemIds` path."""
        sql = """\
-- METRIC: Leak
-- Owner: X
SELECT Customer.ID, Customer.CustomerKey AS CustomerKey
FROM {{ ref('raw_customer') }} AS Customer
"""
        p = load_project(_project(tmp_path, {"customer_leak": sql}))
        results = check_metric_system_ids_in_output(p)
        assert _statuses(results, "METRIC-002") == ["pass"]

    def test_metric_004_counts_entities_not_key_names(self, tmp_path):
        """A CTE reading one non-anchor entity is not multi-entity, even when
        the key it joins on is named on both sides."""
        p = load_project(_project(tmp_path, {"customer_total_order_count": V2_METRIC}))
        results = check_metric_multi_entity_cte(p)
        assert _statuses(results, "METRIC-004") == ["n_a"]

    def test_metric_005_ignores_a_keyed_cte(self, tmp_path):
        """A CTE that groups by a key is not a global scalar, whatever the key
        is called."""
        p = load_project(_project(tmp_path, {"customer_total_order_count": V2_METRIC}))
        results = check_metric_scalar_cte(p)
        assert _statuses(results, "METRIC-005") == ["n_a"]

    def test_test_001_matches_columns_case_insensitively(self, tmp_path):
        """`CustomerName` in the yml and `CustomerName` in the SQL are the same
        column; a case difference is not a stale declaration."""
        root = _project(tmp_path, {"customer_total_order_count": V2_METRIC})
        _write_schema(root, """\
version: 2
models:
  - name: raw_customer
    columns:
      - name: ID
      - name: customername
""")
        results = check_test_column_exists(load_project(root))
        assert _statuses(results, "TEST-001") == ["pass"]

    def test_view_001_judges_the_predicate_not_the_column_name(self, tmp_path):
        """A view filtered on `CustomerKey` is still unfiltered by date, even
        though the key name appears on both entities."""
        view = """\
SELECT W.CustomerKey AS CustomerKey, COUNT(*) AS N
FROM {{ ref('wide_customer') }} AS W
WHERE W.CustomerKey IS NOT NULL
GROUP BY W.CustomerKey
"""
        p = load_project(_project(
            tmp_path, {"customer_total_order_count": V2_METRIC},
            views={"v_customer_summary": view}))
        results = check_view_group_by_no_date(p)
        assert _statuses(results, "VIEW-001") == ["info"]
