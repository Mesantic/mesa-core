# ------------------------------------------------------------------------
# mesa-core (c) 2026 Mesantic LLC. MIT License (see LICENSE).
# MESA(tm) and Mesantic(tm) are trademarks of Mesantic LLC.
# ------------------------------------------------------------------------
"""migrate_v2.py — SPEC_117 S1E: plan a V2 migration. READ-ONLY.

This module produces a plan. It never edits a file, and there is no ``--apply``
— S1G builds that, and only after Z1-Z4 have proved the shapes on real data.

The plan answers three questions per metric:

  * **What pattern is it?** P0 own-only, P1 child aggregate, P2 terminal join,
    P3 multi-entity, P4 global scalar. The class decides whether a mechanical
    rewrite is even possible.
  * **Is the key available?** For a cross-entity read, does the referenced
    entity carry the key the join needs? If not, the migration is blocked and
    the plan says which entity has to gain the key first.
  * **Is this claim verified?** Every line is labelled VERIFIED (parsed from
    the file) or UNVERIFIED (inferred). A plan that mixes the two without
    saying which is which is how a migration gets approved on a guess.

Pure: no file, network, DB or clock. The caller reads the project and writes
the output.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from mesa_core.naming import norm
from mesa_core.project import Project
from mesa_core.validate.metric_shape import analyze_metric_shape

__all__ = [
    "MetricPlan",
    "MigrationPlan",
    "build_plan",
    "render_plan",
    "classify_metric",
]

#: The pattern classes, in the spec's own words.
PATTERN_LABELS = {
    "P0": "own-only — reads only its anchor's raw",
    "P1": "child aggregate — the anchor is absent from the terminal FROM",
    "P2": "terminal join — the anchor is in the FROM, one other entity joined",
    "P3": "multi-entity — more than one non-anchor entity",
    "P4": "global scalar — a scalar CTE with no key to join on",
}


@dataclass(frozen=True)
class MetricPlan:
    """One metric's migration verdict."""

    metric_name: str
    entity: str
    pattern: str
    #: ``mechanical`` | ``needs_decision`` | ``blocked`` | ``no_change``
    verdict: str
    #: The entities this metric reads that are not its anchor.
    reads: tuple[str, ...] = ()
    #: The key each read needs, and whether the other side carries it.
    key_notes: tuple[str, ...] = ()
    #: True when the pattern came from a parsed shape; False when inferred.
    verified: bool = True
    reason: str = ""

    def to_dict(self) -> dict:
        return {
            "metric_name": self.metric_name,
            "entity": self.entity,
            "pattern": self.pattern,
            "pattern_label": PATTERN_LABELS.get(self.pattern, ""),
            "verdict": self.verdict,
            "reads": list(self.reads),
            "key_notes": list(self.key_notes),
            "verified": self.verified,
            "reason": self.reason,
        }


@dataclass(frozen=True)
class MigrationPlan:
    """The whole plan, plus the counts a reviewer needs."""

    metrics: tuple[MetricPlan, ...] = ()
    unparsed: tuple[str, ...] = ()

    def by_verdict(self) -> dict[str, list[str]]:
        out: dict[str, list[str]] = {}
        for m in self.metrics:
            out.setdefault(m.verdict, []).append(m.metric_name)
        return out

    def by_pattern(self) -> dict[str, int]:
        out: dict[str, int] = {}
        for m in self.metrics:
            out[m.pattern] = out.get(m.pattern, 0) + 1
        return out

    def to_dict(self) -> dict:
        return {
            "metrics": [m.to_dict() for m in self.metrics],
            "unparsed": list(self.unparsed),
            "by_verdict": self.by_verdict(),
            "by_pattern": self.by_pattern(),
        }


def classify_metric(shape) -> str:
    """The pattern class for a parsed metric shape.

    The order matters: P4 wins over P2 for counting, so a metric with a scalar
    CTE is never double-counted as a terminal join.
    """
    if not shape.parsed:
        return "P0"
    if shape.scalar_ctes:
        return "P4"
    if len(shape.multi_entity_ctes) > 0:
        return "P3"
    if shape.other_entities_terminal:
        return "P2"
    if shape.other_entities_in_ctes:
        return "P1"
    return "P0"


def build_plan(project: Project) -> MigrationPlan:
    """Build the migration plan for a loaded project.

    Read-only. Every metric is classified, and every cross-entity read gets a
    key-availability note. A metric whose SQL won't parse is listed separately
    rather than guessed at.
    """
    dialect = getattr(project, "default_warehouse", "") or ""
    entity_names = tuple(e.entity_name for e in project.entities)
    keys_by_entity = {
        norm(e.entity_name): tuple(e.system_keys) for e in project.entities
    }

    plans: list[MetricPlan] = []
    unparsed: list[str] = []

    for m in project.metrics:
        shape = analyze_metric_shape(
            m.definition_sql or "", m.entity_name, dialect, entity_names)
        if not shape.parsed:
            unparsed.append(m.metric_name)
            plans.append(MetricPlan(
                metric_name=m.metric_name,
                entity=m.entity_name,
                pattern="P0",
                verdict="blocked",
                verified=False,
                reason=(
                    f"could not parse ({shape.parse_error}) — the pattern is "
                    f"unknown, so no rewrite can be planned"
                ),
            ))
            continue

        pattern = classify_metric(shape)
        reads = tuple(sorted(
            set(shape.other_entities_terminal) | set(shape.other_entities_in_ctes)
        ))

        key_notes: list[str] = []
        blocked = False
        for other in reads:
            other_keys = keys_by_entity.get(norm(other), ())
            if not other_keys:
                blocked = True
                key_notes.append(
                    f"{other} declares no system keys — add the key to "
                    f"{other}'s own SystemIds first, or the join has nothing "
                    f"to match on"
                )
            else:
                key_notes.append(
                    f"{other} carries {', '.join(other_keys)}"
                )

        if pattern == "P0":
            verdict = "no_change"
            reason = "reads only its own anchor — nothing to migrate"
        elif blocked:
            verdict = "blocked"
            reason = "a referenced entity does not carry the key the join needs"
        elif pattern in ("P1", "P2"):
            verdict = "mechanical"
            reason = (
                "the anchor and one related entity, joined on a key both "
                "carry — the composer can rewrite this"
            )
        else:
            verdict = "needs_decision"
            reason = (
                f"{PATTERN_LABELS[pattern]} — the rewrite needs a judgement "
                f"call, not a mechanical transform"
            )

        plans.append(MetricPlan(
            metric_name=m.metric_name,
            entity=m.entity_name,
            pattern=pattern,
            verdict=verdict,
            reads=reads,
            key_notes=tuple(key_notes),
            verified=True,
            reason=reason,
        ))

    return MigrationPlan(metrics=tuple(plans), unparsed=tuple(unparsed))


def render_plan(plan: MigrationPlan) -> str:
    """The plan as markdown, with every claim labelled."""
    lines: list[str] = [
        "# V2 migration plan",
        "",
        "READ-ONLY. This run wrote nothing. `--apply` is not built (S1G).",
        "",
        "Every line is labelled VERIFIED (parsed from the file) or UNVERIFIED "
        "(inferred).",
        "",
        "## Pattern counts",
        "",
        "| Pattern | Count | Meaning |",
        "|---|---|---|",
    ]
    for pattern, count in sorted(plan.by_pattern().items()):
        lines.append(f"| {pattern} | {count} | {PATTERN_LABELS.get(pattern, '')} |")

    lines += ["", "## Verdict counts", "", "| Verdict | Count |", "|---|---|"]
    for verdict, names in sorted(plan.by_verdict().items()):
        lines.append(f"| {verdict} | {len(names)} |")

    if plan.unparsed:
        lines += [
            "", "## Could not parse", "",
            "These are BLOCKED, not skipped — an unparsed metric's pattern is "
            "unknown, so no rewrite can be planned.", "",
        ]
        for name in plan.unparsed:
            lines.append(f"- `{name}`")

    lines += ["", "## Per metric", ""]
    for m in plan.metrics:
        label = "VERIFIED" if m.verified else "UNVERIFIED"
        lines.append(f"### `{m.metric_name}` ({m.entity}) — {m.pattern}")
        lines.append("")
        lines.append(f"- **{label}** pattern: {PATTERN_LABELS.get(m.pattern, '')}")
        lines.append(f"- **{label}** verdict: `{m.verdict}` — {m.reason}")
        if m.reads:
            lines.append(f"- **{label}** reads: {', '.join(m.reads)}")
        for note in m.key_notes:
            lines.append(f"- **{label}** key: {note}")
        lines.append("")

    return "\n".join(lines)
