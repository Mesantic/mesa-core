# ------------------------------------------------------------------------
# mesa-core (c) 2026 Mesantic LLC. MIT License (see LICENSE).
# ------------------------------------------------------------------------
"""SPEC_117 S1A — the loader reads the flat dbt layout.

Before S1A, ``_load_entities`` required ``raw_layer/<Entity>/<Entity>Raw.sql``
and found zero entities in any of the four zoos, because they all use flat
``raw_layer/raw_<entity>.sql`` files. That meant ``mesa evaluate`` proved
nothing about the tooling on the projects that matter most.

The fixture here is invented — two raws, two metrics, one view — so it tests
the loader without dragging a real domain into the repo.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from mesa_core.project import load_project


RAW_ALPHA = """\
/*
  RAW LAYER: Alpha
  Grain: one row per alpha
*/
SELECT
  base64(from_hex(sha256(CAST(Alpha.a_key AS VARCHAR)))) AS ID
  , Alpha.a_key AS SourceKey
  , Alpha.a_name AS AlphaName
  , { 'AlphaKey': Alpha.a_key } AS SystemIds
FROM {{ source('demo', 'alpha') }} AS Alpha
WHERE Alpha.a_key IS NOT NULL
"""

RAW_BETA = """\
/*
  RAW LAYER: Beta
  Grain: one row per beta
*/
SELECT
  base64(from_hex(sha256(CAST(Beta.b_key AS VARCHAR)))) AS ID
  , Beta.b_key AS SourceKey
  , Beta.a_key AS AlphaKey
  , {
      'BetaKey':  Beta.b_key,
      'AlphaKey': Beta.a_key
    } AS SystemIds
FROM {{ source('demo', 'beta') }} AS Beta
WHERE Beta.b_key IS NOT NULL
"""

METRIC_ALPHA = """\
-- METRIC: AlphaCount
-- How many betas each alpha has
-- Owner: Demo Team

SELECT
  Alpha.ID
  , COUNT(Beta.ID) AS AlphaCount
FROM {{ ref('raw_alpha') }} AS Alpha
LEFT JOIN {{ ref('raw_beta') }} AS Beta
  ON Beta.AlphaKey = Alpha.SystemIds.AlphaKey
GROUP BY Alpha.ID
"""

METRIC_BETA = """\
-- METRIC: BetaValue
-- A value on beta itself
-- Owner: Demo Team

SELECT
  Beta.ID
  , Beta.b_key AS BetaValue
FROM {{ ref('raw_beta') }} AS Beta
"""

VIEW_ALPHA = """\
-- MESA View Layer: Alpha BI
SELECT
  WideAlpha.ID AS AlphaID
  , WideAlpha.AlphaName AS AlphaName
FROM {{ ref('wide_alpha') }} AS WideAlpha
"""


@pytest.fixture()
def flat_project(tmp_path: Path) -> Path:
    """A minimal project in the flat dbt layout the zoos use."""
    models = tmp_path / "models"
    (models / "raw_layer").mkdir(parents=True)
    (models / "metric_layer" / "Alpha_Metrics").mkdir(parents=True)
    (models / "metric_layer" / "Beta_Metrics").mkdir(parents=True)
    (models / "view_layer").mkdir(parents=True)
    (models / "wide_layer").mkdir(parents=True)

    (models / "raw_layer" / "raw_alpha.sql").write_text(RAW_ALPHA)
    (models / "raw_layer" / "raw_beta.sql").write_text(RAW_BETA)
    (models / "metric_layer" / "Alpha_Metrics" / "alpha_count.sql").write_text(METRIC_ALPHA)
    (models / "metric_layer" / "Beta_Metrics" / "beta_value.sql").write_text(METRIC_BETA)
    (models / "view_layer" / "v_alpha_bi.sql").write_text(VIEW_ALPHA)

    (tmp_path / "dbt_project.yml").write_text(
        "name: 'demo'\nversion: '1.0.0'\nconfig-version: 2\n"
        "model-paths: [\"models\"]\n")
    return tmp_path


class TestFlatLayoutLoads:
    def test_two_entities_load(self, flat_project):
        project = load_project(flat_project)
        names = sorted(e.entity_name for e in project.entities)
        assert names == ["Alpha", "Beta"]

    def test_entity_casing_comes_from_the_metric_folder(self, flat_project):
        """`raw_alpha` -> `Alpha`, not `Alpha` by luck of title-casing.

        The `<Entity>_Metrics` folder is where the author wrote the casing
        down, so it is the authority.
        """
        project = load_project(flat_project)
        assert {e.entity_name for e in project.entities} == {"Alpha", "Beta"}

    def test_metrics_load_under_their_entity(self, flat_project):
        project = load_project(flat_project)
        by_name = {m.metric_name: m for m in project.metrics}
        assert set(by_name) == {"alpha_count", "beta_value"}
        assert by_name["alpha_count"].entity_name == "Alpha"
        assert by_name["beta_value"].entity_name == "Beta"

    def test_view_infers_entity_from_wide_prefix(self, flat_project):
        """`ref('wide_alpha')` has to resolve, not just `ref('AlphaWide')`."""
        project = load_project(flat_project)
        assert len(project.views) == 1
        assert project.views[0].entity_name == "Alpha"

    def test_system_keys_are_read_off_the_raw(self, flat_project):
        project = load_project(flat_project)
        by_name = {e.entity_name: e for e in project.entities}
        assert by_name["Alpha"].system_keys == ("AlphaKey",)
        assert by_name["Beta"].system_keys == ("BetaKey", "AlphaKey")

    def test_no_entity_load_errors(self, flat_project):
        """No error about the raw or metric layer.

        The loader also notes a missing `sources/` dir, which is a pre-existing
        behaviour unrelated to the layout question this test is about — the
        fixture has no sources/ because it doesn't need one.
        """
        project = load_project(flat_project)
        layout_errors = [e for e in project.load_errors
                         if "raw_layer" in e or "metric_layer" in e
                         or "view_layer" in e]
        assert layout_errors == []


class TestSubfolderLayoutStillWorks:
    """The original layout must keep loading — this is not a replacement."""

    def test_subfolder_layout(self, tmp_path: Path):
        models = tmp_path / "models"
        (models / "raw_layer" / "Alpha").mkdir(parents=True)
        (models / "metric_layer" / "Alpha_Metrics").mkdir(parents=True)
        (models / "view_layer").mkdir(parents=True)
        (models / "wide_layer").mkdir(parents=True)
        (models / "raw_layer" / "Alpha" / "AlphaRaw.sql").write_text(RAW_ALPHA)
        (models / "metric_layer" / "Alpha_Metrics" / "alpha_count.sql").write_text(
            METRIC_ALPHA)
        (tmp_path / "dbt_project.yml").write_text(
            "name: 'demo'\nversion: '1.0.0'\nconfig-version: 2\n"
            "model-paths: [\"models\"]\n")

        project = load_project(tmp_path)
        assert [e.entity_name for e in project.entities] == ["Alpha"]
        assert project.entities[0].system_keys == ("AlphaKey",)


class TestEntityWithoutMetrics:
    def test_title_case_fallback_when_no_metric_folder(self, tmp_path: Path):
        """A raw with no metrics yet still loads, under a title-cased name."""
        models = tmp_path / "models"
        (models / "raw_layer").mkdir(parents=True)
        (models / "metric_layer").mkdir(parents=True)
        (models / "view_layer").mkdir(parents=True)
        (models / "wide_layer").mkdir(parents=True)
        (models / "raw_layer" / "raw_gamma.sql").write_text(RAW_ALPHA)
        (tmp_path / "dbt_project.yml").write_text(
            "name: 'demo'\nversion: '1.0.0'\nconfig-version: 2\n"
            "model-paths: [\"models\"]\n")

        project = load_project(tmp_path)
        assert [e.entity_name for e in project.entities] == ["Gamma"]

    def test_view_entity_fallback_uses_the_resolved_name(self, tmp_path: Path):
        """Regression: `ref('wide_gamma')` with no metric folder gave `Wamma`.

        The fallback title-cased the raw ref string instead of the resolved
        entity, so the first character of `wide_` survived. A view whose entity
        is wrong is worse than one with no entity — it silently attaches to a
        name nothing else uses.
        """
        models = tmp_path / "models"
        (models / "raw_layer").mkdir(parents=True)
        (models / "metric_layer").mkdir(parents=True)
        (models / "view_layer").mkdir(parents=True)
        (models / "wide_layer").mkdir(parents=True)
        (models / "raw_layer" / "raw_gamma.sql").write_text(RAW_ALPHA)
        (models / "view_layer" / "v_gamma_bi.sql").write_text(
            "SELECT G.ID AS GammaID\nFROM {{ ref('wide_gamma') }} AS G\n")
        (tmp_path / "dbt_project.yml").write_text(
            "name: 'demo'\nversion: '1.0.0'\nconfig-version: 2\n"
            "model-paths: [\"models\"]\n")

        project = load_project(tmp_path)
        assert [v.entity_name for v in project.views] == ["Gamma"]

    def test_view_entity_fallback_for_suffix_style(self, tmp_path: Path):
        """The same fallback for `ref('GammaWide')`."""
        models = tmp_path / "models"
        (models / "raw_layer").mkdir(parents=True)
        (models / "metric_layer").mkdir(parents=True)
        (models / "view_layer").mkdir(parents=True)
        (models / "wide_layer").mkdir(parents=True)
        (models / "raw_layer" / "raw_gamma.sql").write_text(RAW_ALPHA)
        (models / "view_layer" / "v_gamma_bi.sql").write_text(
            "SELECT G.ID AS GammaID\nFROM {{ ref('GammaWide') }} AS G\n")
        (tmp_path / "dbt_project.yml").write_text(
            "name: 'demo'\nversion: '1.0.0'\nconfig-version: 2\n"
            "model-paths: [\"models\"]\n")

        project = load_project(tmp_path)
        assert [v.entity_name for v in project.views] == ["Gamma"]
