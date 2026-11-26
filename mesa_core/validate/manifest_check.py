# ------------------------------------------------------------------------
# mesa-core (c) 2026 Mesantic LLC. MIT License (see LICENSE).
# MESA(tm) and Mesantic(tm) are trademarks of Mesantic LLC.
# ------------------------------------------------------------------------
"""manifest_check.py — SPEC_117 S1E: the lineage-keyed raw-to-raw edge detector.

The rule: a raw model never resolves another entity at build time. It carries
that entity's system key as-is, and the join happens where it is needed.

This module reads a dbt ``manifest.json`` and reports every model under a raw
layer whose ``depends_on.nodes`` contains another raw model. That is the
lineage-keyed version of the check — it follows the manifest's own edges rather
than matching on a name suffix, so a raw named anything at all is caught.

**A missing or unreadable manifest is an error, not a skip.** A gate that skips
silently is not a gate: it reports health it never verified. The caller gets an
exception, and the CLI turns it into a non-zero exit.

Pure: no network, no DB, no clock. Reads a dict.
"""
from __future__ import annotations

from dataclasses import dataclass

from mesa_core.naming import entity_of_raw_model, norm

__all__ = [
    "RawEdge",
    "ManifestError",
    "find_raw_to_raw_edges",
    "is_raw_model_node",
]


class ManifestError(ValueError):
    """The manifest is missing, unreadable, or not a manifest.

    Raised rather than returning an empty list, because an empty list means
    "no raw-to-raw edges found" and that is a very different claim.
    """


@dataclass(frozen=True)
class RawEdge:
    """One raw model that depends on another raw model."""

    model: str
    depends_on: str
    model_entity: str | None
    depends_entity: str | None

    def to_dict(self) -> dict:
        return {
            "model": self.model,
            "depends_on": self.depends_on,
            "model_entity": self.model_entity,
            "depends_entity": self.depends_entity,
        }


def is_raw_model_node(node: dict) -> bool:
    """True when a manifest node is a raw-layer model.

    Two signals, either sufficient:

      * the node's path contains a ``raw_layer`` segment — the MESA layout;
      * the node's name resolves to an entity through ``naming`` — the
        ``<Entity>Raw`` / ``raw_<entity>`` conventions.

    The path check is what makes this work for a project that names its raws
    something else entirely, which is the case the name-suffix check misses.
    """
    path = node.get("original_file_path") or node.get("path") or ""
    if "raw_layer" in str(path).replace("\\", "/").split("/"):
        return True
    return entity_of_raw_model(node.get("name") or "") is not None


def find_raw_to_raw_edges(manifest: dict) -> list[RawEdge]:
    """Every raw model whose lineage includes another raw model.

    Args:
        manifest: A parsed dbt ``manifest.json``.

    Returns:
        The edges, sorted by model then dependency. Empty means the manifest
        was read and contains no raw-to-raw edge — a real, verified answer.

    Raises:
        ManifestError: when the manifest is not a manifest. Never returns an
            empty list for a bad input, because that would read as "clean".
    """
    if not isinstance(manifest, dict):
        raise ManifestError(
            "The manifest is not a JSON object. Pass the parsed contents of "
            "target/manifest.json."
        )
    nodes = manifest.get("nodes")
    if not isinstance(nodes, dict):
        raise ManifestError(
            "The manifest has no 'nodes' object. This does not look like a dbt "
            "manifest — check the path, and that `dbt parse` has run."
        )

    raw_nodes = {
        uid: node for uid, node in nodes.items()
        if isinstance(node, dict) and is_raw_model_node(node)
    }

    edges: list[RawEdge] = []
    for uid, node in raw_nodes.items():
        depends = (node.get("depends_on") or {}).get("nodes") or []
        for dep_uid in depends:
            dep = raw_nodes.get(dep_uid)
            if dep is None:
                continue
            model_name = node.get("name") or uid
            dep_name = dep.get("name") or dep_uid
            # A self-reference is not a cross-entity read.
            if norm(model_name) == norm(dep_name):
                continue
            edges.append(RawEdge(
                model=model_name,
                depends_on=dep_name,
                model_entity=entity_of_raw_model(model_name),
                depends_entity=entity_of_raw_model(dep_name),
            ))

    edges.sort(key=lambda e: (e.model, e.depends_on))
    return edges
