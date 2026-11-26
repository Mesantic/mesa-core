# ------------------------------------------------------------------------
# mesa-core (c) 2026 Mesantic LLC. MIT License (see LICENSE).
# MESA(tm) and Mesantic(tm) are trademarks of Mesantic LLC.
# ------------------------------------------------------------------------
"""blast.py — SPEC_117 S1E: the structural blast radius of a changed entity.

The question this answers: *if I change this entity, what has to be rebuilt?*

The answer is a **structural count from the dependency graph** — no time, no
cost, no estimate. That distinction is the whole point of the module. A number
that looks like a cost estimate gets quoted as one, and nobody can defend it.

Two kinds of edge count:

  * a ``ref()`` edge — a model that names the changed model directly;
  * a **cross-entity read** — another entity's metric that reads the changed
    entity through a CTE. This is the edge the old text search missed, and it
    is the one V2 makes common: the metric's terminal FROM is its own anchor,
    so a grep for the changed entity's name finds nothing.

The cross-entity edges are found with :func:`analyze_metric_shape`, not a regex.
A regex cannot tell a CTE read from a comment, and it cannot tell which entity
a ``ref()`` resolves to.

Pure: no file, network, DB or clock.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from mesa_core.naming import entity_of_raw_model, entity_of_wide_model, norm
from mesa_core.project import Project
from mesa_core.validate.metric_shape import analyze_metric_shape

__all__ = [
    "BlastRadius",
    "blast_radius",
    "BASIS",
]

#: The sentence every output carries. A structural count is not a cost estimate,
#: and the difference has to travel with the number.
BASIS = "structural count from the dependency graph — no time or cost estimate"


@dataclass(frozen=True)
class BlastRadius:
    """What a change to one entity reaches.

    ``models`` is every model that has to be rebuilt, grouped by layer.
    ``cross_entity_metrics`` is the subset that reads the entity through a CTE —
    listed separately because those are the edges a text search misses, and
    because they are the ones that make the count larger than the obvious set.
    """

    entity: str
    models: tuple[str, ...] = ()
    cross_entity_metrics: tuple[str, ...] = ()
    basis: str = BASIS

    @property
    def count(self) -> int:
        return len(self.models)

    def by_layer(self) -> dict[str, list[str]]:
        """The models grouped by the layer their name implies."""
        out: dict[str, list[str]] = {}
        for name in self.models:
            out.setdefault(_layer_of(name), []).append(name)
        return out

    def to_dict(self) -> dict:
        return {
            "entity": self.entity,
            "models": list(self.models),
            "count": self.count,
            "cross_entity_metrics": list(self.cross_entity_metrics),
            "by_layer": self.by_layer(),
            "basis": self.basis,
        }


def _layer_of(model_name: str) -> str:
    """The layer a model name implies, for grouping the output.

    A metric is named after its output column (``customer_total_order_count``),
    not after a model convention, so it can't be recognised from the name
    alone. The caller passes the layer it already knows instead — see
    :meth:`BlastRadius.by_layer`.
    """
    low = model_name.lower()
    if entity_of_raw_model(model_name):
        return "raw"
    if entity_of_wide_model(model_name):
        return "wide"
    if low.startswith("v_") or low.startswith("vw_"):
        return "view"
    return "metric"


def _refs_in(sql: str) -> list[str]:
    """Every ``ref('x')`` target in a SQL string."""
    import re

    return [
        m.group(1)
        for m in re.finditer(
            r"\{\{\s*ref\(\s*['\"]([^'\"]+)['\"]\s*\)\s*\}\}", sql, re.I)
    ]


def blast_radius(project: Project, entity: str) -> BlastRadius:
    """Every model that has to be rebuilt when ``entity`` changes.

    Args:
        project: The loaded project.
        entity: The entity name, or any model name that resolves to one.

    Returns:
        A :class:`BlastRadius`. Empty when nothing reads the entity — which is
        a real answer, not an error: an entity nothing reads is STRUCT-006.

    The walk is one level deep on purpose. A transitive closure would be a
    different number with a different meaning, and the spec asks for the
    downstream set of the changed raw, not the whole graph.
    """
    target = norm(entity_of_raw_model(entity) or entity)
    dialect = getattr(project, "default_warehouse", "") or ""

    models: list[str] = []
    cross_entity: list[str] = []

    def _add(name: str) -> None:
        if name not in models:
            models.append(name)

    # The entity's own raw and wide are always rebuilt.
    for e in project.entities:
        if norm(e.entity_name) == target:
            if e.raw_model_name:
                _add(e.raw_model_name)
            else:
                _add(f"raw_{norm(e.entity_name)}")

    for name in (project.wide_sql or {}):
        if norm(entity_of_wide_model(name) or "") == target:
            _add(name)

    # A metric whose anchor is the entity.
    for m in project.metrics:
        if norm(m.entity_name) == target:
            _add(m.metric_name)

    # A metric that reads the entity through a CTE — the edge a text search
    # misses, because the metric's terminal FROM is its own anchor.
    entity_names = tuple(e.entity_name for e in project.entities)
    for m in project.metrics:
        if norm(m.entity_name) == target:
            continue
        shape = analyze_metric_shape(
            m.definition_sql or "", m.entity_name, dialect, entity_names)
        if not shape.parsed:
            continue
        reads = {norm(x) for x in shape.other_entities_in_ctes}
        reads |= {norm(x) for x in shape.other_entities_terminal}
        if target in reads:
            _add(m.metric_name)
            if m.metric_name not in cross_entity:
                cross_entity.append(m.metric_name)

    # A view that ref()s the entity's raw or wide.
    for v in project.views:
        for ref in _refs_in(v.definition_sql or ""):
            ref_entity = (entity_of_raw_model(ref)
                          or entity_of_wide_model(ref))
            if ref_entity and norm(ref_entity) == target:
                _add(v.view_name)
                break

    return BlastRadius(
        entity=entity,
        models=tuple(models),
        cross_entity_metrics=tuple(cross_entity),
    )
