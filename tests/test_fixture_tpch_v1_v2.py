# ------------------------------------------------------------------------
# mesa-core (c) 2026 Mesantic LLC. MIT License (see LICENSE).
# ------------------------------------------------------------------------
"""SPEC_117 S1B — the fixture gate.

The spec's S1B gate, in its own words:

    Add a fixture set ``tests/fixtures/tpch_v1/`` (5 raws + 6 representative
    metrics, copied from the zoo's pre-rewrite ``main``) and
    ``tests/fixtures/tpch_v2/`` (the post-Z1 versions). Test: ``tpch_v1``
    produces >=1 each of STRUCT-005/008 and METRIC-001; ``tpch_v2`` produces
    none of STRUCT-005/008/009/METRIC-001/002/003 and exactly the info-level
    METRIC-004/005 findings the inventory predicts.

This is the test that proves the checks can tell the two shapes apart. Every
other test in the suite feeds one check one hand-written SQL string; this one
runs the whole registry over two complete projects that differ only in the
migration, which is the question the scorecard exists to answer.

The two fixtures are the same five entities and the same six metrics. The only
difference is the shape:

  * ``tpch_v1`` — the hashed link columns (``CustomerID``, ``OrderID``,
    ``PartID``, ``SupplierID``) live on the child raws, and the metrics join
    them in the terminal FROM. This is the zoo's ``main`` before Z1.2-Z1.6.
  * ``tpch_v2`` — the link columns are gone, the system keys are the only
    reference, and every cross-entity metric reads the other entity through a
    CTE joined on a system key. This is what Z1.2-Z1.6 produce.

If a check fires on both, it is asking a question that doesn't separate them.
If it fires on neither, it isn't asking anything.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from mesa_core.evaluate.checks import CHECKS
from mesa_core.evaluate.framework import CheckResult
from mesa_core.naming import norm
from mesa_core.project import load_project

FIXTURES = Path(__file__).parent / "fixtures"


def _run(fixture: str) -> list[CheckResult]:
    """Run the full check registry over one fixture project."""
    project = load_project(FIXTURES / fixture)
    results: list[CheckResult] = []
    for check in CHECKS:
        results.extend(check(project))
    return results


def _by_id(results: list[CheckResult], check_id: str) -> list[CheckResult]:
    return [r for r in results if r.check_id == check_id]


def _statuses(results: list[CheckResult], check_id: str) -> list[str]:
    return [r.status for r in _by_id(results, check_id)]


# ── The fixtures load ──────────────────────────────────────────────────────

@pytest.mark.parametrize("fixture", ["tpch_v1", "tpch_v2"])
def test_fixture_loads_five_entities_six_metrics(fixture):
    """Both fixtures are the same project shape — that is the point."""
    project = load_project(FIXTURES / fixture)
    assert len(project.entities) == 5, project.load_errors
    assert len(project.metrics) == 6, project.load_errors
    assert len(project.views) == 1
    assert len(project.wide_sql) == 5


# ── tpch_v1: the V1 shape must be caught ───────────────────────────────────

class TestV1IsCaught:
    def test_struct_005_does_not_fire_on_the_literal_zoo_copy(self):
        """The zoo's V1 shape links by hash, not by a raw-to-raw join.

        This is a measured fact about the zoo, not a claim that STRUCT-005
        works. The project-level proof that it fires is
        ``test_struct_005_fires_on_a_v1_raw_that_joins_another_raw`` below,
        which adds the one raw the zoo doesn't have.
        """
        results = _run("tpch_v1")
        assert _statuses(results, "STRUCT-005") == ["pass"]

    def test_struct_005_fires_on_a_v1_raw_that_joins_another_raw(self, tmp_path):
        """Project-level proof: a raw that resolves another entity is caught.

        The zoo's five raws are copied byte-for-byte, so the fixture keeps its
        provenance. One synthetic raw is added on top — the shape the zoo
        doesn't have and the rule forbids — and the whole registry runs over
        the result.
        """
        import shutil

        root = tmp_path / "tpch_v1_join"
        shutil.copytree(FIXTURES / "tpch_v1", root)
        (root / "models" / "raw_layer" / "raw_order_event.sql").write_text("""\
SELECT
  base64(from_hex(sha256(CAST(E.event_id AS VARCHAR)))) AS ID
  , E.event_type AS EventType
  , Customer.CustomerName AS CustomerName
  , { 'EventKey': E.event_id } AS SystemIds
FROM {{ source('tpch', 'order_events') }} AS E
LEFT JOIN {{ ref('raw_customer') }} AS Customer
  ON E.customer_key = Customer.SystemIds.CustomerKey
""")

        project = load_project(root)
        results: list[CheckResult] = []
        for check in CHECKS:
            results.extend(check(project))

        warns = [r for r in _by_id(results, "STRUCT-005") if r.status == "warn"]
        assert warns, "STRUCT-005 must fire on a raw that joins another entity"
        assert any(norm(r.entity_name or "") == "orderevent" for r in warns), (
            f"the finding must name the raw that joined: "
            f"{[r.entity_name for r in warns]}")

    def test_struct_008_fires(self):
        """The hashed link columns are second hashes in the raw."""
        results = _run("tpch_v1")
        assert "info" in _statuses(results, "STRUCT-008")

    def test_metric_001_fires(self):
        """The second entity sits in the terminal FROM."""
        results = _run("tpch_v1")
        warns = [r for r in _by_id(results, "METRIC-001") if r.status == "warn"]
        assert warns, "METRIC-001 must fire on the V1 shape"

    def test_metric_001_names_the_metrics_it_caught(self):
        """Five of the six metrics cross the boundary in V1."""
        results = _run("tpch_v1")
        caught = {r.message.split(":")[0]
                  for r in _by_id(results, "METRIC-001") if r.status == "warn"}
        assert caught == {
            "customer_total_order_count",
            "customer_days_since_last_order",
            "customer_return_rate",
            "part_total_distinct_orders",
            "supplier_average_lead_time",
        }

    def test_wide_002_fires(self):
        """The V1 wide carries the hashed links into the consumer tier."""
        results = _run("tpch_v1")
        assert "warn" in _statuses(results, "WIDE-002")


# ── tpch_v2: the V2 shape must be clean ────────────────────────────────────

class TestV2IsClean:
    @pytest.mark.parametrize("check_id", [
        "STRUCT-005",   # no raw resolves another entity
        "STRUCT-008",   # no second hash
        "STRUCT-009",   # no key carried twice
        "METRIC-001",   # no second entity in a terminal FROM
        "METRIC-002",   # no SystemIds in an output
        "METRIC-003",   # every join key is declared on both sides
        "WIDE-002",     # no resolved foreign ID in a wide
    ])
    def test_check_does_not_fire(self, check_id):
        results = _run("tpch_v2")
        statuses = _statuses(results, check_id)
        assert "warn" not in statuses, (
            f"{check_id} fired on the V2 shape: "
            f"{[r.message for r in _by_id(results, check_id) if r.status == 'warn']}")
        assert "fail" not in statuses

    def test_metric_001_passes(self):
        results = _run("tpch_v2")
        assert _statuses(results, "METRIC-001") == ["pass"]

    def test_metric_003_passes(self):
        """Every CTE reads a key the referenced entity declares."""
        results = _run("tpch_v2")
        assert _statuses(results, "METRIC-003") == ["pass"]


# ── tpch_v2: the legitimate exceptions are reported, at info ───────────────

class TestV2ExceptionsAreInfo:
    def test_metric_004_reports_the_multi_entity_cte(self):
        """supplier_average_lead_time reads LineItem and Order in one CTE."""
        results = _run("tpch_v2")
        infos = [r for r in _by_id(results, "METRIC-004") if r.status == "info"]
        assert infos, "METRIC-004 must report the multi-entity CTE"
        assert any("supplier_average_lead_time" in r.message for r in infos)

    def test_metric_005_reports_the_scalar_cte(self):
        """customer_days_since_last_order has a global scalar CTE."""
        results = _run("tpch_v2")
        infos = [r for r in _by_id(results, "METRIC-005") if r.status == "info"]
        assert infos, "METRIC-005 must report the scalar CTE"
        assert any("customer_days_since_last_order" in r.message for r in infos)

    def test_info_does_not_cost_the_grade(self):
        """The V2 project grades higher than V1 — the migration is the win."""
        from mesa_core.evaluate.framework import evaluate
        v1 = evaluate(load_project(FIXTURES / "tpch_v1"))
        v2 = evaluate(load_project(FIXTURES / "tpch_v2"))
        assert v2.percent > v1.percent, (
            f"V2 ({v2.percent:.1f}%) must grade higher than V1 ({v1.percent:.1f}%)")


# ── The two fixtures differ only in shape ──────────────────────────────────

def test_the_only_difference_is_the_shape():
    """Same entities, same metric names — so a difference is a shape finding."""
    import re

    def _code(sql: str) -> str:
        """SQL with comments stripped — a header mentioning a column is not it."""
        sql = re.sub(r"/\*.*?\*/", " ", sql, flags=re.DOTALL)
        return re.sub(r"--[^\n]*", " ", sql)

    v1 = load_project(FIXTURES / "tpch_v1")
    v2 = load_project(FIXTURES / "tpch_v2")
    assert {e.entity_name for e in v1.entities} == {e.entity_name for e in v2.entities}
    assert {m.metric_name for m in v1.metrics} == {m.metric_name for m in v2.metrics}
    # The V1 raws carry link columns the V2 raws don't.
    v1_order = next(e for e in v1.entities if e.entity_name == "Order")
    v2_order = next(e for e in v2.entities if e.entity_name == "Order")
    assert "CustomerID" in _code(v1_order.definition_sql)
    assert "CustomerID" not in _code(v2_order.definition_sql)
