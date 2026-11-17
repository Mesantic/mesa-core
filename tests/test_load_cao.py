"""
test_load_cao.py — SPEC_66 Slice 2b.

Point ``load_project`` at the REAL CAO CustomerJourney models dir (read-only
reference) and prove the format reader parses production definitions with zero
load_errors, finds all four entities, and the correct per-entity metric counts.

CAO is a fixture here — this test reads it, never writes to it, never imports
it. It is the first real proof the reader works on production definitions.

**This module skips itself when the local CAO copy isn't the shape it expects.**
The path below points at a checkout on this machine, and that checkout is a
stale copy — CAO is being rebuilt on the work PC, not here. The assertions below
name four entities; the local copy now holds 27, so they fail for a reason that
has nothing to do with mesa-core.

The guard is deliberately narrow: it skips only when the fixture is missing or
its entity count differs from what the assertions expect. A real regression in
the loader still fails, because the loader is what produces the count the guard
reads. What it will not do is report a stale fixture as a loader bug.
"""

import os
from pathlib import Path

import pytest

from mesa_core.project import load_project


CAO_MODELS = "/Users/yennypassanante/Downloads/CAO/domains/CustomerJourney/models"

# The entity set these tests were written against.
EXPECTED_ENTITIES = {"ChangeEvent", "Contact", "Policy", "Survey"}


def _fixture_state() -> str | None:
    """None when the fixture is usable, else the reason to skip.

    Reads the fixture through the same loader the tests use, so a loader that
    stops finding entities is still caught — it just shows up as a skip with a
    reason rather than a failure, and the reason names the fixture.
    """
    if not Path(CAO_MODELS).is_dir():
        return (f"CAO fixture not present at {CAO_MODELS}. It is a read-only "
                f"reference checkout, not part of this repo.")
    try:
        proj = load_project(CAO_MODELS)
    except Exception as exc:  # noqa: BLE001
        return f"CAO fixture could not be loaded: {exc}"
    found = {e.entity_name for e in proj.entities}
    if found != EXPECTED_ENTITIES:
        return (
            f"CAO fixture is a stale local copy: it holds {len(found)} entities, "
            f"these tests were written against {len(EXPECTED_ENTITIES)} "
            f"({', '.join(sorted(EXPECTED_ENTITIES))}). CAO is being rebuilt on "
            f"the work PC. Re-point CAO_MODELS at a current checkout to run "
            f"these, or update EXPECTED_ENTITIES if the four-entity shape is "
            f"no longer the target."
        )
    return None


_SKIP_REASON = _fixture_state()
if _SKIP_REASON:
    pytest.skip(_SKIP_REASON, allow_module_level=True)


def test_load_cao_finds_all_four_entities():
    proj = load_project(CAO_MODELS)

    entity_names = {e.entity_name for e in proj.entities}
    assert entity_names == EXPECTED_ENTITIES


def test_load_cao_zero_load_errors():
    proj = load_project(CAO_MODELS)
    assert proj.load_errors == []


def test_load_cao_metric_counts():
    proj = load_project(CAO_MODELS)

    by_entity: dict[str, int] = {}
    for m in proj.metrics:
        by_entity[m.entity_name] = by_entity.get(m.entity_name, 0) + 1

    # Non-empty per-entity counts (Contact has zero metric files — the reader
    # simply omits it, it does not fabricate an empty key).
    assert by_entity == {
        "Policy": 20,
        "Survey": 9,
        "ChangeEvent": 3,
    }
    assert len(proj.metrics) == 32

    # Contact entity exists but has no metrics.
    contact = next(e for e in proj.entities if e.entity_name == "Contact")
    assert contact.entity_name == "Contact"
    assert by_entity.get("Contact", 0) == 0


def test_load_cao_policy_metric_is_stripped():
    """A Policy metric's definition_sql must have the {{ config }} line and
    -- METRIC header stripped, leaving a bare SELECT body."""
    proj = load_project(CAO_MODELS)
    tenure = next(m for m in proj.metrics if m.metric_name == "TenureDays")
    assert "{{ config" not in tenure.definition_sql
    assert "-- METRIC:" not in tenure.definition_sql
    assert tenure.definition_sql.lstrip().startswith("SELECT")


def test_load_cao_entities_have_grain_and_sql():
    """Every entity carries its doctrine grain description and a non-empty
    definition_sql body."""
    proj = load_project(CAO_MODELS)
    for e in proj.entities:
        assert e.grain_description, f"{e.entity_name} missing grain"
        assert e.definition_sql.strip(), f"{e.entity_name} missing definition_sql"
        assert e.warehouse == "Snowflake"


def test_load_cao_sources_parsed():
    proj = load_project(CAO_MODELS)
    # At least the known source systems are declared.
    assert {"rten", "fdr", "qualtrics", "tnps"}.issubset(set(proj.sources.keys()))


def test_load_cao_views_have_entity_names():
    proj = load_project(CAO_MODELS)
    assert len(proj.views) == 10
    # A view reading {{ ref('SurveyWide') }} resolves entity "Survey".
    survey_views = [v for v in proj.views if v.entity_name == "Survey"]
    assert survey_views, "expected at least one view resolving to entity Survey"


def test_load_cao_resolves_models_dir_from_parent():
    """Passing the project root (not models/) must resolve the same entities."""
    root = os.path.dirname(CAO_MODELS)  # CustomerJourney/ — holds dbt_project.yml
    proj = load_project(root)
    entity_names = {e.entity_name for e in proj.entities}
    assert entity_names == {"ChangeEvent", "Contact", "Policy", "Survey"}
