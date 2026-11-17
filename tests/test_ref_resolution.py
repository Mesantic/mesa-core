# ------------------------------------------------------------------------
# mesa-core (c) 2026 Mesantic LLC. MIT License (see LICENSE).
# ------------------------------------------------------------------------
"""SPEC_117 S1A — ref() resolution must know every name a project can use.

`_known_ref_names` decides whether a `ref()` is broken. If it misses a name the
project legitimately uses, a healthy project reports a failure — which is what
happened to all four zoos before S1A (ten broken refs on the DuckDB zoo alone).

The combiner case is the subtle one: the entity is spelled `LineItem` in the
metric folder, but the generated combiner is `lineitem_metrics`. Registering
only `line_item_metrics` leaves the real name unresolved.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from mesa_core.evaluate.checks import _known_ref_names
from mesa_core.project import load_project


RAW = """\
SELECT
  base64(from_hex(sha256(CAST(X.x_key AS VARCHAR)))) AS ID
  , { 'XKey': X.x_key } AS SystemIds
FROM {{ source('demo', 'x') }} AS X
"""

METRIC = """\
-- METRIC: XCount
-- Owner: Demo Team
SELECT
  X.ID
  , COUNT(*) AS XCount
FROM {{ ref('raw_{entity}') }} AS X
GROUP BY X.ID
"""

SOURCES_YML = """\
version: 2
sources:
  - name: demo
    tables:
      - name: x
"""


def _project(tmp_path: Path, entity: str) -> Path:
    models = tmp_path / "models"
    (models / "raw_layer").mkdir(parents=True)
    (models / "metric_layer" / f"{entity}_Metrics").mkdir(parents=True)
    (models / "view_layer").mkdir(parents=True)
    (models / "wide_layer").mkdir(parents=True)
    (models / "raw_layer" / f"raw_{entity.lower()}.sql").write_text(RAW)
    (models / "metric_layer" / f"{entity}_Metrics" / "x_count.sql").write_text(
        METRIC.format(entity=entity.lower()))
    (models / "_sources.yml").write_text(SOURCES_YML)
    (tmp_path / "dbt_project.yml").write_text(
        "name: 'demo'\nversion: '1.0.0'\nconfig-version: 2\n"
        "model-paths: [\"models\"]\n")
    return tmp_path


class TestCombinerNameRegistration:
    def test_both_spellings_of_a_compound_entity_combiner_resolve(self, tmp_path):
        """`LineItem` -> both `line_item_metrics` and `lineitem_metrics`.

        The zoo names the model `lineitem_metrics`. Registering only the
        snake-cased form leaves the real name unresolved, so a metric that
        reads the combiner reports as a broken ref.
        """
        project = load_project(_project(tmp_path, "LineItem"))
        names = _known_ref_names(project)
        assert "lineitem_metrics" in names, (
            "the zoo's actual combiner name must resolve")
        assert "line_item_metrics" in names, (
            "the snake-cased form must resolve too")

    def test_simple_entity_combiner_resolves(self, tmp_path):
        project = load_project(_project(tmp_path, "Customer"))
        assert "customer_metrics" in _known_ref_names(project)

    def test_both_raw_and_wide_spellings_resolve(self, tmp_path):
        project = load_project(_project(tmp_path, "LineItem"))
        names = _known_ref_names(project)
        for expected in ("raw_lineitem", "raw_line_item",
                         "wide_lineitem", "wide_line_item",
                         "LineItemRaw", "LineItemWide"):
            assert expected in names, f"{expected} must resolve"


class TestNoFalseBrokenRefs:
    def test_a_project_using_only_real_names_has_no_broken_refs(self, tmp_path):
        """The end-to-end version: a healthy project must not report STRUCT-001."""
        from mesa_core.evaluate.checks import check_broken_refs

        project = load_project(_project(tmp_path, "LineItem"))
        results = check_broken_refs(project)
        failures = [r for r in results if r.status == "fail"]
        assert failures == [], [r.message for r in failures]
