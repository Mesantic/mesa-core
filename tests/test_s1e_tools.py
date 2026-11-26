# ------------------------------------------------------------------------
# mesa-core (c) 2026 Mesantic LLC. MIT License (see LICENSE).
# ------------------------------------------------------------------------
"""SPEC_117 S1E — blast radius, manifest check, and the migration plan.

Three tools, and the thing they share is that each one has to be honest about
what it does NOT know:

  * `blast-radius` prints a structural count and says so. It is not a cost
    estimate, and the sentence travels with the number.
  * `check-manifest` treats a missing manifest as an ERROR. A gate that skips
    silently is not a gate.
  * `migrate-v2 --plan` labels every claim VERIFIED or UNVERIFIED, and writes
    nothing.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from mesa_core.compiler.blast import BASIS, blast_radius
from mesa_core.migrate_v2 import build_plan, classify_metric, render_plan
from mesa_core.project import load_project
from mesa_core.validate.manifest_check import (
    ManifestError,
    find_raw_to_raw_edges,
    is_raw_model_node,
)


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

OWN_METRIC = """\
-- METRIC: TotalPrice
-- Owner: X
SELECT Orders.ID, Orders.TotalPrice AS TotalPrice
FROM {{ ref('raw_order') }} AS Orders
"""

CROSS_METRIC = """\
-- METRIC: TotalOrderCount
-- Owner: X
WITH OrderByCustomer AS (
  SELECT Orders.SystemIds.CustomerKey AS CustomerKey
    , COUNT(DISTINCT Orders.ID) AS TotalOrderCount
  FROM {{ ref('raw_order') }} AS Orders
  GROUP BY 1
)
SELECT Customer.ID
  , COALESCE(OrderByCustomer.TotalOrderCount, 0) AS TotalOrderCount
FROM {{ ref('raw_customer') }} AS Customer
LEFT JOIN OrderByCustomer
  ON OrderByCustomer.CustomerKey = Customer.SystemIds.CustomerKey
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


# ── blast-radius ───────────────────────────────────────────────────────────

class TestBlastRadius:
    def test_the_entitys_own_raw_is_included(self, tmp_path):
        p = load_project(_project(tmp_path, {"order_total_price": OWN_METRIC}))
        result = blast_radius(p, "Customer")
        assert "raw_customer" in result.models

    def test_a_metric_on_the_entity_is_included(self, tmp_path):
        p = load_project(_project(tmp_path, {"customer_total_order_count": CROSS_METRIC}))
        result = blast_radius(p, "Customer")
        assert "customer_total_order_count" in result.models

    def test_a_cross_entity_metric_is_found(self, tmp_path):
        """The edge a text search misses: the metric's terminal FROM is its own
        anchor, so grepping for `raw_customer` finds the CTE but not the read."""
        p = load_project(_project(tmp_path, {"customer_total_order_count": CROSS_METRIC}))
        result = blast_radius(p, "Order")
        assert "customer_total_order_count" in result.cross_entity_metrics

    def test_a_view_reading_the_wide_is_included(self, tmp_path):
        view = """\
SELECT W.ID AS ID, W.CustomerName AS CustomerName
FROM {{ ref('wide_customer') }} AS W
"""
        p = load_project(_project(
            tmp_path, {"order_total_price": OWN_METRIC},
            views={"v_customer": view}))
        result = blast_radius(p, "Customer")
        assert "v_customer" in result.models

    def test_the_basis_sentence_is_always_present(self, tmp_path):
        """A structural count is not a cost estimate, and the difference has to
        travel with the number."""
        p = load_project(_project(tmp_path, {"order_total_price": OWN_METRIC}))
        result = blast_radius(p, "Customer")
        assert result.basis == BASIS
        assert "no time or cost estimate" in result.basis

    def test_an_entity_nothing_reads_returns_just_itself(self, tmp_path):
        p = load_project(_project(tmp_path, {"order_total_price": OWN_METRIC}))
        result = blast_radius(p, "Customer")
        assert result.models == ("raw_customer",)

    def test_models_are_grouped_by_layer(self, tmp_path):
        p = load_project(_project(tmp_path, {"customer_total_order_count": CROSS_METRIC}))
        layers = blast_radius(p, "Customer").by_layer()
        assert "raw" in layers
        assert "metric" in layers

    def test_to_dict_shape(self, tmp_path):
        p = load_project(_project(tmp_path, {"order_total_price": OWN_METRIC}))
        d = blast_radius(p, "Customer").to_dict()
        assert d["entity"] == "Customer"
        assert d["count"] == len(d["models"])
        assert d["basis"] == BASIS


# ── check-manifest ─────────────────────────────────────────────────────────

def _manifest(nodes: dict) -> dict:
    return {"nodes": nodes}


def _raw_node(name: str, depends: list[str], path: str = "models/raw_layer/x.sql") -> dict:
    return {
        "name": name,
        "original_file_path": path,
        "depends_on": {"nodes": depends},
    }


class TestManifestCheck:
    def test_a_raw_to_raw_edge_is_found(self):
        manifest = _manifest({
            "model.a.raw_order": _raw_node("raw_order", ["model.a.raw_customer"]),
            "model.a.raw_customer": _raw_node("raw_customer", []),
        })
        edges = find_raw_to_raw_edges(manifest)
        assert len(edges) == 1
        assert edges[0].model == "raw_order"
        assert edges[0].depends_on == "raw_customer"

    def test_a_clean_manifest_returns_nothing(self):
        manifest = _manifest({
            "model.a.raw_order": _raw_node("raw_order", ["source.a.orders"]),
            "model.a.raw_customer": _raw_node("raw_customer", []),
        })
        assert find_raw_to_raw_edges(manifest) == []

    def test_a_self_reference_is_not_an_edge(self):
        manifest = _manifest({
            "model.a.raw_order": _raw_node("raw_order", ["model.a.raw_order"]),
        })
        assert find_raw_to_raw_edges(manifest) == []

    def test_a_missing_nodes_key_raises(self):
        """A gate that skips silently is not a gate."""
        with pytest.raises(ManifestError, match="no 'nodes'"):
            find_raw_to_raw_edges({})

    def test_a_non_dict_raises(self):
        with pytest.raises(ManifestError):
            find_raw_to_raw_edges("not a manifest")

    def test_the_raw_layer_path_is_recognised(self):
        node = {"name": "something_odd", "original_file_path": "models/raw_layer/x.sql"}
        assert is_raw_model_node(node)

    def test_the_naming_convention_is_recognised(self):
        assert is_raw_model_node({"name": "raw_order", "original_file_path": "x.sql"})
        assert is_raw_model_node({"name": "OrderRaw", "original_file_path": "x.sql"})

    def test_a_metric_is_not_a_raw(self):
        assert not is_raw_model_node(
            {"name": "total_order_count", "original_file_path": "models/metric_layer/x.sql"})

    def test_a_raw_named_anything_is_caught_by_its_path(self):
        """The case a name-suffix check misses."""
        manifest = _manifest({
            "model.a.weird_name": _raw_node("weird_name", ["model.a.other_weird"]),
            "model.a.other_weird": _raw_node("other_weird", []),
        })
        edges = find_raw_to_raw_edges(manifest)
        assert len(edges) == 1


# ── migrate-v2 --plan ──────────────────────────────────────────────────────

class TestMigrationPlan:
    def test_an_own_only_metric_is_no_change(self, tmp_path):
        p = load_project(_project(tmp_path, {"order_total_price": OWN_METRIC}))
        plan = build_plan(p)
        m = next(x for x in plan.metrics if x.metric_name == "order_total_price")
        assert m.pattern == "P0"
        assert m.verdict == "no_change"

    def test_a_cross_entity_metric_is_mechanical(self, tmp_path):
        """The V2 shape is P1: the related entity is read inside a CTE, so the
        anchor is absent from that CTE's FROM. P2 is the V1 shape, where the
        second entity sits in the terminal FROM."""
        p = load_project(_project(tmp_path, {"customer_total_order_count": CROSS_METRIC}))
        plan = build_plan(p)
        m = next(x for x in plan.metrics if x.metric_name == "customer_total_order_count")
        assert m.pattern == "P1"
        assert m.verdict == "mechanical"

    def test_a_v1_terminal_join_is_p2(self, tmp_path):
        v1 = """\
-- METRIC: TotalOrderCount
-- Owner: X
SELECT Customer.ID
  , COALESCE(COUNT(DISTINCT Orders.ID), 0) AS TotalOrderCount
FROM {{ ref('raw_customer') }} AS Customer
LEFT JOIN {{ ref('raw_order') }} AS Orders
  ON Customer.ID = Orders.CustomerID
GROUP BY Customer.ID
"""
        p = load_project(_project(tmp_path, {"customer_total_order_count": v1}))
        plan = build_plan(p)
        m = next(x for x in plan.metrics if x.metric_name == "customer_total_order_count")
        assert m.pattern == "P2"
        assert m.verdict == "mechanical"

    def test_a_missing_key_blocks_the_metric(self, tmp_path):
        """The referenced entity declares no system keys, so the join has
        nothing to match on."""
        no_keys = """\
SELECT
  base64(from_hex(sha256(CAST(O.o_orderkey AS VARCHAR)))) AS ID
  , O.o_totalprice AS TotalPrice
FROM {{ source('demo', 'orders') }} AS O
"""
        root = _project(tmp_path, {"customer_total_order_count": CROSS_METRIC})
        (root / "models" / "raw_layer" / "raw_order.sql").write_text(no_keys)
        plan = build_plan(load_project(root))
        m = next(x for x in plan.metrics if x.metric_name == "customer_total_order_count")
        assert m.verdict == "blocked"
        assert any("declares no system keys" in n for n in m.key_notes)

    def test_every_claim_is_labelled(self, tmp_path):
        p = load_project(_project(tmp_path, {"customer_total_order_count": CROSS_METRIC}))
        text = render_plan(build_plan(p))
        assert "VERIFIED" in text
        assert "READ-ONLY" in text

    def test_the_plan_says_apply_is_not_built(self, tmp_path):
        p = load_project(_project(tmp_path, {"order_total_price": OWN_METRIC}))
        text = render_plan(build_plan(p))
        assert "--apply" in text
        assert "not built" in text

    def test_an_unparseable_metric_is_blocked_not_skipped(self, tmp_path):
        p = load_project(_project(tmp_path, {"order_broken": "-- METRIC: X\n-- Owner: Y\nSELECT FROM WHERE (("}))
        plan = build_plan(p)
        assert "order_broken" in plan.unparsed
        m = next(x for x in plan.metrics if x.metric_name == "order_broken")
        assert m.verdict == "blocked"
        assert m.verified is False

    def test_pattern_counts_add_up(self, tmp_path):
        p = load_project(_project(tmp_path, {
            "order_total_price": OWN_METRIC,
            "customer_total_order_count": CROSS_METRIC,
        }))
        plan = build_plan(p)
        assert sum(plan.by_pattern().values()) == len(plan.metrics)

    def test_classify_prefers_p4_over_p2(self):
        """A scalar CTE wins over a terminal join, so the two never double-count."""
        class _Shape:
            parsed = True
            scalar_ctes = ("AsOfValue",)
            multi_entity_ctes = ()
            other_entities_terminal = ("order",)
            other_entities_in_ctes = ()
        assert classify_metric(_Shape()) == "P4"

    def test_classify_p3_for_multi_entity(self):
        class _Shape:
            parsed = True
            scalar_ctes = ()
            multi_entity_ctes = ("X",)
            other_entities_terminal = ()
            other_entities_in_ctes = ("a", "b")
        assert classify_metric(_Shape()) == "P3"
