# ------------------------------------------------------------------------
# mesa-core (c) 2026 Mesantic LLC. MIT License (see LICENSE).
# MESA(tm) and Mesantic(tm) are trademarks of Mesantic LLC.
# ------------------------------------------------------------------------
"""raw_boundary.py — the V2 checks (SPEC_117 S1B).

The rule these checks enforce, in the words the tools use everywhere:

    A raw model carries another entity's system key as-is, inside `SystemIds`,
    and nothing else. It never joins that entity's raw, and it never hashes that
    entity's key — the only hash in a raw is its own `ID`. If a metric needs the
    other entity, it reads it through a `WITH` CTE that filters or aggregates it
    down to the anchor's grain, then joins on a system key both entities carry.
    The anchor's raw is the only thing in the terminal `FROM`; the filter lives
    inside the CTE, not in the `ON` clause; and the system key never shows up in
    the metric's two output columns.

**Severity is the design.** A tool that flags every cross-entity read as a
violation gets switched off in a week, because "except when it can't" is real —
SPEC_117 §2 lists fifteen cases where V2 doesn't apply. So:

  * `warn` for the shapes that are wrong and fixable (a terminal join, a key in
    the output, a filter in the ON).
  * `info` for the shapes that are legitimate and worth naming (a global scalar
    with no key to join on, a multi-hop metric). `info` is its own status: shown
    on the scorecard, excluded from the grade, and distinguishable from `pass`.
  * `n_a` when the check doesn't apply, or had nothing to read.

A check that cannot parse the SQL reports `info` "couldn't parse, not judged".
It earns no credit and costs none — a silent pass on unparseable SQL is how a
gate stops being a gate.

Pure: no file, network, DB or clock.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from mesa_core.evaluate.framework import CheckResult
from mesa_core.naming import (
    entity_of_combiner_model,
    entity_of_raw_model,
    entity_of_wide_model,
    norm,
)
from mesa_core.project import Project
from mesa_core.validate.metric_shape import MetricShape, analyze_metric_shape

__all__ = [
    "check_metric_terminal_cross_entity",
    "check_metric_system_ids_in_output",
    "check_metric_join_key_declared",
    "check_metric_multi_entity_cte",
    "check_metric_scalar_cte",
    "check_raw_cross_entity_join",
    "check_entity_unconsumed",
    "check_raw_unused_column",
    "check_raw_foreign_hash",
    "check_raw_duplicate_key",
    "check_raw_key_wrapped",
    "check_raw_inner_join_shared_source",
    "check_raw_foreign_key_component",
    "check_wide_duplicate_key",
    "check_wide_packed_foreign_id",
    "check_view_group_by_no_date",
    "check_test_column_exists",
    "RAW_BOUNDARY_CHECKS",
]


# ── Shared helpers ──────────────────────────────────────────────────────────

def _pass(check_id: str, entity: str | None, message: str,
          weight: float = 1.0) -> CheckResult:
    return CheckResult(check_id=check_id, entity_name=entity, status="pass",
                       weight=weight, message=message)


def _warn(check_id: str, entity: str | None, message: str, why: str, ref: str,
          weight: float = 1.0) -> CheckResult:
    return CheckResult(check_id=check_id, entity_name=entity, status="warn",
                       weight=weight, message=message, why=why, ref=ref)


def _info(check_id: str, entity: str | None, message: str, why: str, ref: str,
          weight: float = 1.0) -> CheckResult:
    """An `info` line: visible on the scorecard, excluded from the grade."""
    return CheckResult(check_id=check_id, entity_name=entity, status="info",
                       weight=weight, message=message, why=why, ref=ref)


def _n_a(check_id: str, entity: str | None, message: str,
         weight: float = 1.0) -> CheckResult:
    return CheckResult(check_id=check_id, entity_name=entity, status="n_a",
                       weight=weight, message=message)


def _unparsed(check_id: str, entity: str | None, metric: str,
              reason: str | None) -> CheckResult:
    """A check that could not read the SQL: info, so it earns no credit."""
    return _info(
        check_id, entity,
        f"{metric}: couldn't parse, not judged ({reason})",
        "a check that silently passes on SQL it can't read is worse than no "
        "check — it reports health it never verified.",
        "simplify the SQL, or report the parse failure so the parser can be "
        "taught the construct.",
    )


def _shape_for(project: Project, metric, dialect: str) -> MetricShape:
    """The parsed shape of one metric, cached per project.

    Five checks each need every metric's shape, and `analyze_metric_shape` runs
    sqlglot over the whole SQL. Without a cache that is five full parses of the
    project — on the CAO project (127 metrics) each check cost ~0.9s, so the
    five together cost 4.5s of pure re-parsing.

    The cache lives on the Project instance, keyed by metric name. A Project is
    loaded once and scored once, so the lifetime is right: no stale entries, no
    cross-project leakage, and nothing to invalidate.
    """
    cache = getattr(project, "_metric_shape_cache", None)
    if cache is None:
        cache = {}
        try:
            object.__setattr__(project, "_metric_shape_cache", cache)
        except (AttributeError, TypeError):
            # A frozen Project can't take the attribute — fall through to an
            # uncached parse rather than failing the check.
            cache = None

    key = (metric.metric_name, dialect)
    if cache is not None and key in cache:
        return cache[key]

    shape = analyze_metric_shape(
        metric.definition_sql or "",
        metric.entity_name,
        dialect,
        tuple(e.entity_name for e in project.entities),
    )
    if cache is not None:
        cache[key] = shape
    return shape


def _dialect_of(project: Project) -> str:
    return getattr(project, "default_warehouse", "") or ""


def _entity_keys(project: Project) -> dict[str, tuple[str, ...]]:
    """``norm(entity) -> system keys`` for every loaded entity."""
    return {norm(e.entity_name): tuple(e.system_keys) for e in project.entities}


def _match_paren(sql: str, open_idx: int) -> int:
    """Index of the ``)`` matching the ``(`` at ``open_idx``.

    Local copy rather than an import from ``checks.py``: ``checks.py`` imports
    this module, so importing back would be a cycle. Same paren-balancing rule
    the rest of the codebase uses — a lazy regex stops at ``AS STRING`` inside a
    ``CAST`` and reports a phantom alias.
    """
    depth = 0
    for i in range(open_idx, len(sql)):
        ch = sql[i]
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth == 0:
                return i
    return len(sql)


# ── METRIC-001: a second entity in the terminal FROM ────────────────────────

def check_metric_terminal_cross_entity(project: Project) -> list[CheckResult]:
    """METRIC-001 — the anchor's raw is the only thing in the terminal FROM.

    This is the check that replaces STRUCT-003's cross-entity branch. STRUCT-003
    asked ``ref.endswith("Raw")``, which cannot tell a build-time hash join from
    a CTE on a system key — both contain ``ref('raw_order')``. This asks where
    the second entity sits, which is the question that actually separates them.

    Two shapes fire it:
      * a non-anchor entity read outside a CTE — in the terminal FROM/JOIN
        chain, or inside a derived table or SELECT-list subquery (the same read
        wrapped in parentheses);
      * a filter in a terminal ON clause that isn't plain key equality.
    """
    results: list[CheckResult] = []
    dialect = _dialect_of(project)
    fired = False

    for m in project.metrics:
        shape = _shape_for(project, m, dialect)
        if not shape.parsed:
            results.append(_unparsed("METRIC-001", m.entity_name,
                                     m.metric_name, shape.parse_error))
            continue

        problems: list[str] = []
        direct = [e for e in shape.other_entities_terminal
                  if e not in shape.other_entities_in_subqueries]
        if direct:
            problems.append(
                "reads " + ", ".join(direct) + " in the terminal FROM")
        if shape.other_entities_in_subqueries:
            problems.append(
                "reads " + ", ".join(shape.other_entities_in_subqueries)
                + " in a subquery outside a CTE")
        if shape.terminal_on_filters:
            problems.append(
                f"{len(shape.terminal_on_filters)} filter(s) in a terminal ON")

        if problems:
            fired = True
            results.append(_warn(
                "METRIC-001", m.entity_name,
                f"{m.metric_name}: {'; '.join(problems)}",
                "a second entity in the terminal FROM is a join at read time on "
                "whatever key the ON names — if that key is a hashed link, every "
                "read pays for a 44-character string join, and the raw layer "
                "stops being the place the relationship is declared.",
                "move the other entity into a WITH CTE that filters or "
                "aggregates it to the anchor's grain, join on a system key both "
                "entities carry, and put any filter inside the CTE rather than "
                "in the ON.",
            ))

    if not fired and not any(r.check_id == "METRIC-001" for r in results):
        results.append(_pass(
            "METRIC-001", None,
            "no metric reads a second entity in its terminal FROM"))
    return results


# ── METRIC-002: a SystemIds path in the output ──────────────────────────────

def check_metric_system_ids_in_output(project: Project) -> list[CheckResult]:
    """METRIC-002 — the system key is a join key, never a business column.

    A metric returns exactly two columns: the anchor's ID and the value. A key
    in the output means the metric is carrying identity, not measuring
    something, and it breaks the two-column contract the combiner relies on.
    """
    results: list[CheckResult] = []
    dialect = _dialect_of(project)
    fired = False

    for m in project.metrics:
        shape = _shape_for(project, m, dialect)
        if not shape.parsed:
            results.append(_unparsed("METRIC-002", m.entity_name,
                                     m.metric_name, shape.parse_error))
            continue
        if shape.system_ids_in_output:
            fired = True
            results.append(_warn(
                "METRIC-002", m.entity_name,
                f"{m.metric_name}: exposes {', '.join(shape.system_ids_in_output)} "
                f"in its output",
                "the system key is how two entities are joined, not something a "
                "consumer reads — a key in the output breaks the two-column "
                "metric contract and leaks an internal identifier into the wide "
                "layer.",
                "drop the key from the SELECT list and keep it only in the CTE "
                "and the ON clause.",
            ))

    if not fired and not any(r.check_id == "METRIC-002" for r in results):
        results.append(_pass(
            "METRIC-002", None,
            "no metric exposes a SystemIds path in its output"))
    return results


# ── METRIC-003: the join key is declared on both sides ──────────────────────

def check_metric_join_key_declared(project: Project) -> list[CheckResult]:
    """METRIC-003 — a terminal join's key must be in both entities' system_keys.

    This is case C1 and C2 from SPEC_117 §2. Carrying "the system key" only
    works if the *other* entity's `SystemIds` also holds that key — otherwise
    the later join has nothing to match, and the metric silently returns NULL
    for every row.

    The check reads the key names off the parsed ON clause and compares them to
    the anchor's declared keys, then reads every ``alias.SystemIds.Key`` inside
    the CTEs and compares each to the *referenced* entity's declared keys. A key
    present on one side and absent on the other is the failure this exists to
    catch. When no key was compared anywhere (a V1 metric joins on IDs), the
    result is ``n_a`` — "nothing to check" is not "checked and clean".
    """
    results: list[CheckResult] = []
    dialect = _dialect_of(project)
    keys_by_entity = _entity_keys(project)
    fired = False
    checked = 0

    for m in project.metrics:
        shape = _shape_for(project, m, dialect)
        if not shape.parsed:
            results.append(_unparsed("METRIC-003", m.entity_name,
                                     m.metric_name, shape.parse_error))
            continue

        # The referenced side (C1): every SystemIds key a CTE reads must be
        # declared by the entity it reads it from.
        for cte in shape.ctes:
            for entity, key in cte.system_id_reads:
                declared = keys_by_entity.get(entity or "", ())
                if not declared:
                    # Unknown entity, or one that declares no keys at all — the
                    # raw hasn't been migrated, which is the raw's finding.
                    continue
                checked += 1
                if not any(_same_key(key, d) for d in declared):
                    fired = True
                    results.append(_warn(
                        "METRIC-003", m.entity_name,
                        f"{m.metric_name}: CTE {cte.name} reads {key} from "
                        f"{entity}, which doesn't declare it in SystemIds "
                        f"(has: {', '.join(declared)})",
                        "the CTE matches on a key the other entity's raw never "
                        "carries — the join matches nothing, the metric returns "
                        "NULL for every row, and it looks like a data problem "
                        "rather than a modelling one.",
                        "add the key to that entity's own SystemIds from its own "
                        "sources first. If its sources don't have it, adding a "
                        "source is a scope decision — stop and ask.",
                    ))

        if not shape.terminal_join_keys:
            continue

        anchor_keys = keys_by_entity.get(norm(m.entity_name), ())
        if not anchor_keys:
            # The anchor declares no keys at all. That is a different finding —
            # the raw hasn't been migrated — and reporting it here would blame
            # the metric for the raw's state.
            continue

        for left, right in shape.terminal_join_keys:
            # Only a join that reaches a CTE or another entity is in scope.
            # A join between two columns of the anchor is the anchor's business.
            key_names = _key_names_in(left) + _key_names_in(right)
            if not key_names:
                continue
            checked += len(key_names)
            missing = [k for k in key_names
                       if not any(_same_key(k, ak) for ak in anchor_keys)]
            if missing:
                fired = True
                results.append(_warn(
                    "METRIC-003", m.entity_name,
                    f"{m.metric_name}: join key {', '.join(missing)} is not "
                    f"declared in {m.entity_name}'s SystemIds "
                    f"(has: {', '.join(anchor_keys)})",
                    "a join on a key the entity doesn't carry matches nothing — "
                    "the metric returns NULL for every row and looks like a data "
                    "problem rather than a modelling one.",
                    "add the key to that entity's own SystemIds from its own "
                    "sources first. If its sources don't have it, adding a "
                    "source is a scope decision — stop and ask.",
                ))

    if not fired and not any(r.check_id == "METRIC-003" for r in results):
        if checked:
            results.append(_pass(
                "METRIC-003", None,
                f"all {checked} SystemIds join key(s) are declared by the "
                f"entity that carries them"))
        else:
            results.append(_n_a(
                "METRIC-003", None,
                "no metric joins on a SystemIds key — not judged"))
    return results


_KEY_PATH_RE = re.compile(r"SystemIds[._:]([A-Za-z_][A-Za-z0-9_]*)")


def _key_names_in(column_ref: str) -> list[str]:
    """The SystemIds member names in a column reference, if any."""
    return _KEY_PATH_RE.findall(column_ref or "")


def _same_key(a: str, b: str) -> bool:
    return norm(a) == norm(b)


# ── METRIC-004: a CTE reading 2+ non-anchor entities (allowed, info) ────────

def check_metric_multi_entity_cte(project: Project) -> list[CheckResult]:
    """METRIC-004 — case C6 / decision D-3. Allowed, reported at info.

    A multi-hop metric (Customer → Order → LineItem) needs two non-anchor
    entities, and AVG and COUNT DISTINCT don't roll up through an intermediate
    grain. Chaining one CTE per entity would change the number. So one CTE that
    joins both on system keys and aggregates to the anchor's grain is the
    correct shape, and this reports it without costing the grade.
    """
    results: list[CheckResult] = []
    dialect = _dialect_of(project)
    found = False

    for m in project.metrics:
        shape = _shape_for(project, m, dialect)
        if not shape.parsed:
            continue
        if shape.multi_entity_ctes:
            found = True
            results.append(_info(
                "METRIC-004", m.entity_name,
                f"{m.metric_name}: CTE {', '.join(shape.multi_entity_ctes)} "
                f"reads {len(shape.entity_names())} non-anchor entities",
                "a multi-hop metric can't be split into one CTE per entity "
                "without changing the number — AVG and COUNT DISTINCT don't roll "
                "up through an intermediate grain. One CTE joined on system keys "
                "is the correct shape.",
                "no action needed. Confirm every join inside the CTE is on a "
                "system key both sides carry, and that it aggregates to the "
                "anchor's grain.",
            ))

    if not found:
        results.append(_n_a(
            "METRIC-004", None,
            "no metric needs a multi-entity CTE"))
    return results


# ── METRIC-005: a scalar CTE with no key (allowed, info) ────────────────────

def check_metric_scalar_cte(project: Project) -> list[CheckResult]:
    """METRIC-005 — case C5 / decision D-4. Allowed, reported at info.

    "Latest order date in the dataset" is a global scalar. The rule says join on
    a system key, and there isn't one — so the shape is a named scalar CTE
    joined with CROSS JOIN. That is correct, and this names it rather than
    flagging it.
    """
    results: list[CheckResult] = []
    dialect = _dialect_of(project)
    found = False

    for m in project.metrics:
        shape = _shape_for(project, m, dialect)
        if not shape.parsed:
            continue
        if shape.scalar_ctes:
            found = True
            results.append(_info(
                "METRIC-005", m.entity_name,
                f"{m.metric_name}: scalar CTE {', '.join(shape.scalar_ctes)} "
                f"reads another entity with no join key",
                "a global scalar has no key to join on, so the rule's "
                "'join on a system key' can't apply. A named scalar CTE joined "
                "with CROSS JOIN is the correct shape and keeps the value "
                "auditable.",
                "no action needed. Keep the CTE named and keep the CROSS JOIN "
                "explicit — an inline subquery in the SELECT list is harder to "
                "review and is a lint violation on some warehouses.",
            ))

    if not found:
        results.append(_n_a(
            "METRIC-005", None,
            "no metric reads a global scalar from another entity"))
    return results


# ── STRUCT-005: a raw resolves another entity ───────────────────────────────

def check_raw_cross_entity_join(project: Project) -> list[CheckResult]:
    """STRUCT-005 — a raw ref()s or joins another entity's raw.

    Wraps the verifier's ``MESA_RAW_CROSS_ENTITY_JOIN`` so the scorecard shows
    it. The verifier is the authority; this is the scorecard's view of it.
    """
    from mesa_core.validate.mesa_verifier import (
        CODE_CROSS_ENTITY_JOIN,
        verify_raw_contract,
    )

    results: list[CheckResult] = []
    fired = False

    # Prefer lineage over naming heuristics: when a raw model name does not
    # match raw naming convention, this registry still maps it to its entity.
    registry: dict[str, str] = {}
    for e in project.entities:
        if e.raw_model_name:
            registry[e.raw_model_name] = e.entity_name
        # Keep conventional aliases for mixed fixtures and hand-written tests.
        registry.setdefault(f"raw_{norm(e.entity_name)}", e.entity_name)
        registry.setdefault(f"{norm(e.entity_name)}raw", e.entity_name)

    for e in project.entities:
        vr = verify_raw_contract(
            e.definition_sql or "",
            identity_column=e.identity_column,
            entity_name=e.entity_name,
            entity_registry=registry,
        )
        hits = [f for f in vr.findings if f.code == CODE_CROSS_ENTITY_JOIN]
        if hits:
            fired = True
            results.append(_warn(
                "STRUCT-005", e.entity_name,
                hits[0].message,
                "a raw that resolves another entity at build time pays for that "
                "join on every rebuild, and it moves a declared relationship "
                "into build SQL where nobody reading the STRUCTs can see it.",
                hits[0].suggestion,
            ))

    if not fired:
        results.append(_pass(
            "STRUCT-005", None,
            "no raw model resolves another entity"))
    return results


# ── STRUCT-008: a hash that isn't the entity's own ID ───────────────────────

def check_raw_foreign_hash(project: Project) -> list[CheckResult]:
    """STRUCT-008 — a raw hashes a value that isn't its own ID.

    Wraps the verifier's ``MESA_RAW_FOREIGN_HASH``. A second hash is either a
    link to another entity (carry the key instead) or a child-row identity
    inside a nested array (legal, and the reason this is its own finding).

    **Severity is `info`, per SPEC_117's S1B table.** The verifier still blocks
    it — ``MESA_RAW_FOREIGN_HASH`` is a ``block`` code and ``mesa validate``
    refuses the model. The scorecard reports it at info because the same shape
    is legitimate for a child-row hash inside a nested array, and a scorecard
    that costs grade for a legal pattern gets switched off. The block stays
    where it belongs: the gate.
    """
    from mesa_core.validate.mesa_verifier import (
        CODE_FOREIGN_HASH,
        verify_raw_contract,
    )

    results: list[CheckResult] = []
    fired = False
    for e in project.entities:
        vr = verify_raw_contract(
            e.definition_sql or "",
            identity_column=e.identity_column,
            entity_name=e.entity_name,
        )
        hits = [f for f in vr.findings if f.code == CODE_FOREIGN_HASH]
        # SPEC_117 S1B: a struct whose only key is `ID` and whose value is a
        # hash is a *legacy hashed link*. The verifier can't see it — the alias
        # is `ID`, which is the identity column, so it is skipped by design —
        # and the enrichment count deliberately excludes it. The scorecard is
        # where it gets named, at info, because existing projects carry these
        # and a migration has to find them.
        legacy = _legacy_link_carrier_hashes(e.definition_sql or "")
        if hits or legacy:
            fired = True
            if hits:
                message = hits[0].message
                suggestion = hits[0].suggestion
            else:
                message = (
                    f"{e.entity_name}: legacy hashed link(s) "
                    f"({', '.join(legacy)}) — a struct whose only key is ID "
                    f"and whose value is a hash"
                )
                suggestion = (
                    "carry the other entity's system key as-is inside "
                    "SystemIds and drop the hash. A hashed link is the V1 "
                    "shape: it resolves the other entity at build time and "
                    "the hash can't be joined on a key the other side carries."
                )
            results.append(_info(
                "STRUCT-008", e.entity_name,
                message,
                "the only hash in a raw is the entity's own identity. A second "
                "hash is a link to another entity, which means the raw is "
                "resolving that entity at build time — unless it identifies "
                "this entity's own child rows inside a nested array, which is "
                "legal. `mesa validate` blocks the second-hash shape; this "
                "line is the scorecard's view, and it also names the legacy "
                "hashed link the verifier skips by design.",
                suggestion,
            ))

    if not fired:
        results.append(_pass(
            "STRUCT-008", None,
            "no raw model hashes a value other than its own ID"))
    return results


# A struct constructor whose only key is `ID` — the legacy hashed link.
_LINK_CARRIER_CTOR_RE = re.compile(
    r"(?i)OBJECT_CONSTRUCT_KEEP_NULL\s*\(")
_LINK_CARRIER_KEY_RE = re.compile(r"'([A-Za-z][A-Za-z0-9_]*)'\s*,")
_HASH_IN_BODY_RE = re.compile(
    r"(?i)\b(SHA256|SHA2_BINARY|SHA2|SHA1|MD5|HASH|FARM_FINGERPRINT)\s*\(")


def _legacy_link_carrier_hashes(sql: str) -> list[str]:
    """Aliases of structs that are a pure hashed link (``{'ID': hash(...)}``).

    SPEC_117 S1B calls this shape a *legacy hashed link*: a struct whose own
    top-level keys are exactly ``{id}`` and whose value is a hash call. It is
    not enrichment (``checks.py`` excludes it from the count) and it is not a
    foreign hash the verifier can name (the alias is ``ID``, the identity
    column). It is still the V1 shape, so the scorecard reports it.

    Both the Snowflake doctrine form (``OBJECT_CONSTRUCT_KEEP_NULL('ID', ...)``)
    and the DuckDB/BigQuery literal form (``{'ID': ...}``) are recognised.
    """
    out: list[str] = []
    for m in _LINK_CARRIER_CTOR_RE.finditer(sql):
        open_idx = m.end() - 1
        close_idx = _match_paren(sql, open_idx)
        body = sql[open_idx + 1:close_idx]
        keys = {k.lower() for k in _LINK_CARRIER_KEY_RE.findall(body)}
        if keys != {"id"} or not _HASH_IN_BODY_RE.search(body):
            continue
        alias_m = re.search(r"\bAS\s+([A-Za-z_][A-Za-z0-9_]*)",
                            sql[close_idx + 1:], re.I)
        alias = alias_m.group(1) if alias_m else "<unnamed>"
        if alias not in out:
            out.append(alias)
    return out


# ── STRUCT-006: an entity nothing consumes ─────────────────────────────────

def check_entity_unconsumed(project: Project) -> list[CheckResult]:
    """STRUCT-006 — an entity with no metrics, no views, and no reader.

    SPEC_114 §4.8. An entity that nothing reads is either a raw someone built
    and abandoned, or a raw whose consumers were deleted and the raw was left
    behind. Both are worth naming: the first is wasted rebuild cost on every
    run, the second is a stale definition that will drift from its source
    without anyone noticing.

    The entity's own wide does not count as a consumer — a wide is generated
    from the entity, so it exists whether or not anyone reads the entity. A
    metric, a view, or another model's ``ref()`` is a real consumer.
    """
    results: list[CheckResult] = []
    fired = False

    # Every ref() target across metrics and views, resolved to an entity.
    consumed: set[str] = set()
    for m in project.metrics:
        for ref in _refs_in(m.definition_sql or ""):
            ent = entity_of_raw_model(ref)
            if ent:
                consumed.add(ent)
    for v in project.views:
        for ref in _refs_in(v.definition_sql or ""):
            ent = entity_of_raw_model(ref)
            if ent:
                consumed.add(ent)

    for e in project.entities:
        ent = norm(e.entity_name)
        has_metrics = any(norm(m.entity_name) == ent for m in project.metrics)
        has_views = any(norm(v.entity_name) == ent for v in project.views)
        if has_metrics or has_views or ent in consumed:
            continue
        fired = True
        results.append(_warn(
            "STRUCT-006", e.entity_name,
            f"{e.entity_name} has no metrics, no views, and no model reads it",
            "an entity nothing reads is either a raw someone built and "
            "abandoned, or one whose consumers were deleted and the raw was "
            "left behind. Either way it is rebuilt on every run and drifts from "
            "its source with nobody watching.",
            "add the metric or view that needs it, or remove the raw. If it is "
            "a deliberate staging entity, record why in its doctrine header.",
        ))

    if not fired:
        results.append(_pass(
            "STRUCT-006", None,
            "every entity has at least one consumer"))
    return results


def _refs_in(sql: str) -> list[str]:
    """Every ``ref('x')`` target in a SQL string."""
    return [m.group(1) for m in _REF_RE.finditer(sql)]


_REF_RE = re.compile(r"\{\{\s*ref\(\s*['\"]([^'\"]+)['\"]\s*\)\s*\}\}", re.I)


# ── STRUCT-007: a raw column nothing names ─────────────────────────────────

# Columns that are never a finding: the identity, the audit stamps, the system
# key container, and the entity's own source key (D-10 removes it for its own
# reason, not this one).
_STRUCT007_EXEMPT = frozenset({
    "id", "sourcekey", "sourcekeys", "systemids", "systemid",
    "systemidentifiers", "sourcesystemids", "_loaded_at", "loadedat",
    "lastmodifieddate", "created_at", "updated_at", "createdat", "updatedat",
})

# A projection whose value is a struct literal or constructor. Its NAME is a
# container, not a column — the columns are its members, and those are named
# individually. Flagging `Contact` or `SegmentProfile` as "a column nothing
# names" is noise: the members inside them are what a consumer reads.
_STRUCT_VALUE_RE = re.compile(
    r"^\s*(\{|STRUCT\s*\(|OBJECT_CONSTRUCT)", re.IGNORECASE)


def _struct_container_aliases(sql: str) -> set[str]:
    """Aliases whose projection is a struct literal/constructor, lowercased.

    Comments are stripped from each item first. A doctrine header sits between
    the comma and the struct — ``-- Contact Info (STRUCT ...)`` then ``{`` — so
    a ``^\\s*\\{`` test against the raw item never matches, and every struct
    container gets reported as an unused column.
    """
    from mesa_core.validate.metric_shape import _substitute_jinja

    probe, _ = _substitute_jinja(sql)
    out: set[str] = set()
    for item in _top_level_select_items(probe):
        clean = re.sub(r"--[^\n]*", " ", item)
        clean = re.sub(r"/\*.*?\*/", " ", clean, flags=re.DOTALL)
        m = re.search(r"\bAS\s+([A-Za-z_][A-Za-z0-9_]*)\s*$", clean.strip(), re.I)
        if not m:
            continue
        if _STRUCT_VALUE_RE.match(clean[:m.start()]):
            out.add(m.group(1).lower())
    return out


def check_raw_unused_column(project: Project) -> list[CheckResult]:
    """STRUCT-007 — a raw column no metric, view, or yml test names.

    SPEC_114 §4.8. A column nothing reads is carried on every rebuild for no
    reason. It is ``info``, not ``warn``: a raw is allowed to carry a column a
    consumer will need next quarter, and a tool that flags that gets switched
    off.

    The wide's pass-through does not count as a consumer — the wide carries
    every column by construction, so counting it would make this check fire
    never. A yml-declared column does count: someone wrote it down.
    """
    results: list[CheckResult] = []
    fired = False
    judged = 0

    # Every identifier named anywhere outside the raws themselves.
    named: set[str] = set()
    for m in project.metrics:
        named |= _identifiers_in(m.definition_sql or "")
    for v in project.views:
        named |= _identifiers_in(v.definition_sql or "")
    for cols in (project.sidecar_columns or {}).values():
        named |= {c.lower() for c in cols}

    for e in project.entities:
        sql = e.definition_sql or ""
        cols = _declared_columns(sql)
        if not cols or "*" in cols:
            continue
        judged += 1
        containers = _struct_container_aliases(sql)
        unused = sorted(
            c for c in cols
            if c.lower() not in _STRUCT007_EXEMPT
            and c.lower() not in containers
            and not c.lower().startswith("systemids_")
            and c.lower() not in named
        )
        if unused:
            fired = True
            results.append(_info(
                "STRUCT-007", e.entity_name,
                f"{e.entity_name}: {len(unused)} column(s) nothing names "
                f"({', '.join(unused[:6])}{'...' if len(unused) > 6 else ''})",
                "a column nothing reads is carried on every rebuild for no "
                "reason. It is info, not a warning: a raw may legitimately carry "
                "a column a consumer needs next quarter.",
                "drop the column, or name it in a metric, view, or yml test so "
                "the intent is recorded.",
            ))

    if not fired:
        if judged:
            results.append(_pass(
                "STRUCT-007", None,
                f"every raw column is named somewhere ({judged} raws checked)"))
        else:
            results.append(_n_a(
                "STRUCT-007", None,
                "no raw columns could be read — not judged"))
    return results


_IDENT_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


def _identifiers_in(sql: str) -> set[str]:
    """Every identifier in a SQL string, lowercased.

    Deliberately loose: this is a "is the name mentioned anywhere" test, and a
    false negative (a column reported unused when it is used) is the failure
    mode that matters. Comments are stripped so a doctrine header can't make a
    column look used.
    """
    text = re.sub(r"--[^\n]*", " ", sql)
    text = re.sub(r"/\*.*?\*/", " ", text, flags=re.DOTALL)
    return {m.group(0).lower() for m in _IDENT_RE.finditer(text)}


# ── STRUCT-012: a flat column that is another entity's key component ───────

def check_raw_foreign_key_component(project: Project) -> list[CheckResult]:
    """STRUCT-012 — Tier B. Not built, and it says so.

    The check would ask: does a flat column on this raw equal a *component* of
    another entity's ``ID`` hash? Answering it needs the other raw's hash
    inputs, resolved through ``parse_id_components`` — and that resolver does
    not exist yet.

    SPEC_117 is explicit about what to do in that case: ship ``not_built`` and
    say so, rather than matching on column names. A name match would fire on
    every ``CustomerKey`` in the product, because the same key name legitimately
    appears on several entities — that is the whole point of a system key.

    ``n_a`` with a reason, not ``pass``: an unbuilt check must never look like a
    clean one.
    """
    return [_n_a(
        "STRUCT-012", None,
        "not built — needs parse_id_components to resolve another raw's hash "
        "inputs; matching on column names would fire on every shared key name")]


# ── STRUCT-009: the same value carried twice ────────────────────────────────

def check_raw_duplicate_key(project: Project) -> list[CheckResult]:
    """STRUCT-009 — the same source expression inside SystemIds AND flat.

    Case V5. Carrying the key twice is the C2 shape: it widens the raw for no
    benefit, and the two copies can drift. The measured result (C2, DuckDB SF1)
    was that a duplicate flat column was *slower*, not faster.
    """
    results: list[CheckResult] = []
    fired = False

    for e in project.entities:
        sql = e.definition_sql or ""
        dupes = _duplicate_key_expressions(sql)
        if not dupes:
            continue
        fired = True
        # A key that is a component of the entity's OWN composite identity is
        # carried flat for a reason: the ID hash is built from it, and a
        # consumer reading the ID's parts needs it. That is `info`, not `warn`
        # — the duplicate is the entity's own natural key, not a foreign link.
        own_key = [name for name, is_component in dupes if is_component]
        foreign = [name for name, is_component in dupes if not is_component]
        if foreign:
            results.append(_warn(
                "STRUCT-009", e.entity_name,
                f"carries {', '.join(foreign)} both inside SystemIds and as a "
                f"flat column",
                "the key is carried twice, so the raw is wider than it needs to "
                "be and the two copies can disagree. The measured result was "
                "that the duplicate flat column was slower, not faster.",
                "keep the copy inside SystemIds and drop the flat column. If a "
                "consumer needs it flat, that is a view's job.",
            ))
        if own_key:
            results.append(_info(
                "STRUCT-009", e.entity_name,
                f"carries {', '.join(own_key)} both inside SystemIds and as a "
                f"flat column — a component of this entity's own composite ID",
                "a part of the entity's own natural key is carried flat because "
                "the ID hash is built from it. That is not a foreign link, so "
                "it is reported at info: the duplicate is the entity's own key, "
                "and dropping it would remove a column the ID is derived from.",
                "leave it if a consumer reads the ID's parts; otherwise keep the "
                "copy inside SystemIds only.",
            ))

    if not fired:
        results.append(_pass(
            "STRUCT-009", None,
            "no raw carries the same key twice"))
    return results


def _identity_hash_expr(sql: str) -> str:
    """The expression that produces the ``ID`` column, or ``""``.

    Whitespace is collapsed to a single space rather than removed, so a
    component key can still be found inside a ``CAST`` (see ``_expr_in_id``).

    Comments are stripped from each item first. A doctrine comment sits between
    the ID projection and the next comma — ``AS ID`` then ``-- Core Identity``
    — so an ``AS ID$`` test against the raw item never matches and the
    composite-key rule silently degrades to "no own key".
    """
    for item in _top_level_select_items(sql):
        clean = re.sub(r"--[^\n]*", " ", item)
        clean = re.sub(r"/\*.*?\*/", " ", clean, flags=re.DOTALL)
        m = re.search(r"\bAS\s+ID\s*$", clean.strip(), re.I)
        if m:
            return re.sub(r"\s+", " ", clean[:m.start()]).strip()
    return ""


def _duplicate_key_expressions(sql: str) -> list[tuple[str, bool]]:
    """``(alias, is_own_key_component)`` for keys carried in SystemIds and flat.

    Reads the struct body and the flat aliases, then compares the *expressions*
    rather than the names — two columns can share a name and hold different
    values, and comparing names would report a false duplicate.

    ``is_own_key_component`` is True when the duplicated expression also appears
    in the entity's own ``ID`` hash. That is the composite-key case: the flat
    column is a part of the entity's natural key, not a foreign link, so the
    caller reports it at info instead of warn.

    Two things this has to get right, both of which produced a false positive
    on the first run:

    1. ``CAST(x AS VARCHAR)`` contains an ``AS``. A flat-alias scan that doesn't
       balance parentheses reads ``VARCHAR`` as a column alias. The scan below
       only looks at top-level select items, so a cast inside one is invisible.
    2. ``SourceKey`` is the entity's OWN key, not a duplicate of a foreign one.
       D-10 removes it because it is the entity's key twice, but that is a
       different finding — reporting it here would fire on every raw in the zoo.
    """
    from mesa_core.validate.system_keys import _find_container, SYSTEM_IDS_ALIASES

    struct_exprs: set[str] = set()
    for alias in SYSTEM_IDS_ALIASES:
        span = _find_container(sql, alias)
        if span is None:
            continue
        body = sql[span[0]:span[1]]
        for m in re.finditer(r"['\"][A-Za-z_][A-Za-z0-9_]*['\"]\s*:\s*([^,}]+)", body):
            struct_exprs.add(_norm_expr(m.group(1)))
        for item in re.split(r",(?![^()]*\))", body):
            m = re.search(r"\bAS\s+([A-Za-z_][A-Za-z0-9_]*)\s*$", item.strip(), re.I)
            if m:
                struct_exprs.add(_norm_expr(item[:m.start()]))

    if not struct_exprs:
        return []

    id_expr = _identity_hash_expr(sql)

    # Only top-level select items, so a CAST's inner `AS` can't be read as an
    # alias. `_top_level_select_items` balances parens and braces.
    dupes: list[tuple[str, bool]] = []
    seen: set[str] = set()
    for item in _top_level_select_items(sql):
        clean = re.sub(r"--[^\n]*", " ", item)
        clean = re.sub(r"/\*.*?\*/", " ", clean, flags=re.DOTALL)
        m = re.search(r"\bAS\s+([A-Za-z_][A-Za-z0-9_]*)\s*$", clean.strip(), re.I)
        if not m:
            continue
        alias = m.group(1)
        if alias in SYSTEM_IDS_ALIASES or alias.startswith("SystemIds_"):
            continue
        # The entity's own key is D-10's finding, not this one.
        if alias in ("SourceKey", "ID"):
            continue
        expr = _norm_expr(clean[:m.start()])
        if expr in struct_exprs and alias not in seen:
            seen.add(alias)
            dupes.append((alias, _expr_in_id(expr, id_expr)))
    return dupes


def _expr_in_id(expr: str, id_expr: str) -> bool:
    """True when ``expr`` is a component of the entity's own ``ID`` hash.

    Compared with whitespace collapsed to a single space rather than removed,
    so a key inside a ``CAST`` still matches: the ID expression contains
    ``CAST(LineItem.l_linenumber AS VARCHAR)``, and the key is
    ``LineItem.l_linenumber`` — with whitespace stripped the key runs straight
    into ``ASVARCHAR`` and a word-boundary test fails.
    """
    if not expr or not id_expr:
        return False
    haystack = re.sub(r"\s+", " ", id_expr).lower()
    needle = re.sub(r"\s+", " ", expr).lower()
    return re.search(
        r"(?<![a-z0-9_.])" + re.escape(needle) + r"(?![a-z0-9_])",
        haystack,
    ) is not None


def _top_level_select_items(sql: str) -> list[str]:
    """The terminal SELECT's items, split on top-level commas.

    Balances parentheses and braces, so a struct literal or a CAST stays in one
    piece. Without the brace tracking, `{'A': x, 'B': y}` splits into two items
    and each half looks like a column.
    """
    from mesa_core.validate.metric_shape import _substitute_jinja

    probe, _ = _substitute_jinja(sql)
    start = re.search(r"\bSELECT\b", probe, re.I)
    if not start:
        return []
    i = start.end()
    depth = 0
    items: list[str] = []
    current: list[str] = []
    while i < len(probe):
        ch = probe[i]
        if ch in ("'", '"'):
            j = i + 1
            while j < len(probe):
                if probe[j] == ch:
                    if j + 1 < len(probe) and probe[j + 1] == ch:
                        j += 2
                        continue
                    break
                j += 1
            current.append(probe[i:j + 1])
            i = j + 1
            continue
        if ch in "({":
            depth += 1
        elif ch in ")}":
            depth -= 1
        elif depth == 0 and ch == ",":
            items.append("".join(current))
            current = []
            i += 1
            continue
        elif depth == 0 and re.match(r"\bFROM\b", probe[i:], re.I):
            break
        current.append(ch)
        i += 1
    items.append("".join(current))
    return [it for it in items if it.strip()]


def _norm_expr(expr: str) -> str:
    return re.sub(r"\s+", "", (expr or "")).lower()


# ── STRUCT-010: a key wrapped in a function ─────────────────────────────────

def check_raw_key_wrapped(project: Project) -> list[CheckResult]:
    """STRUCT-010 — a SystemIds member wrapped in TRIM/UPPER/CAST/COALESCE.

    Case V6. A system key is carried *as-is*. Wrapping it means the value in
    the struct no longer equals the value in the source, so a later join on it
    silently matches nothing — or worse, matches the wrong rows.
    """
    results: list[CheckResult] = []
    fired = False
    wrapper = re.compile(
        r"['\"][A-Za-z_][A-Za-z0-9_]*['\"]\s*:\s*"
        r"(TRIM|UPPER|LOWER|CAST|COALESCE|CONCAT|SUBSTR|SUBSTRING)\s*\(",
        re.I)

    for e in project.entities:
        sql = e.definition_sql or ""
        hits = wrapper.findall(sql)
        if hits:
            fired = True
            results.append(_warn(
                "STRUCT-010", e.entity_name,
                f"wraps a SystemIds member in {', '.join(sorted(set(h.upper() for h in hits)))}",
                "a system key is carried as-is. Wrapping it means the value in "
                "the struct no longer equals the value in the source, so a later "
                "join on it matches nothing or matches the wrong rows.",
                "carry the bare column. If the source needs normalising, do it "
                "in the source or in the metric's CTE, not in the key.",
            ))

    if not fired:
        results.append(_pass(
            "STRUCT-010", None,
            "no raw wraps a SystemIds member in a function"))
    return results


# ── STRUCT-011: an INNER JOIN that decides which rows exist ─────────────────

def check_raw_inner_join_shared_source(project: Project) -> list[CheckResult]:
    """STRUCT-011 — case C3/V8. An INNER JOIN to a source another entity reads.

    Removing an INNER JOIN changes the row count, not just the columns. That is
    a membership decision, and it belongs in the metric or the view where it can
    be seen — not buried in a raw.

    **The rule is narrower than "any INNER JOIN", and the narrowness is the
    point.** SPEC_117's S1B table says it fires when a raw uses ``INNER JOIN``
    to a table *another entity's raw also reads*, and does **not** fire on a
    ``LEFT JOIN`` to a shared source where every column is the entity's own
    (V9). A raw joining its own sources is unlimited — that is enrichment, not a
    violation — so a check that fired on every INNER JOIN would flag the
    ordinary case and get switched off.

    So the question asked here is: does this INNER JOIN reach a table that a
    *different* entity also reads? If the table is only this entity's own, the
    join is the entity's business.
    """
    results: list[CheckResult] = []
    fired = False

    # norm(entity) -> the source tables that entity's raw reads.
    sources_by_entity: dict[str, set[str]] = {}
    for e in project.entities:
        sources_by_entity[norm(e.entity_name)] = _source_tables_in(
            e.definition_sql or "")

    for e in project.entities:
        sql = e.definition_sql or ""
        own = norm(e.entity_name)
        shared: list[str] = []

        for table in _inner_join_targets(sql):
            key = norm(table)
            # Another entity reads this same table.
            others = [ent for ent, tables in sources_by_entity.items()
                      if ent != own and key in tables]
            if others and table not in shared:
                shared.append(table)

        if shared:
            fired = True
            results.append(_warn(
                "STRUCT-011", e.entity_name,
                f"INNER JOINs {', '.join(shared)}, which another entity's raw "
                f"also reads",
                "an INNER JOIN in a raw drops rows. Removing it later changes "
                "the row count, not just the columns, so the filter has to move "
                "somewhere visible rather than being deleted. It matters more "
                "when the table is shared: two entities now disagree about which "
                "rows exist, and neither can tell.",
                "move the filter to the metric or view that needs it. This needs "
                "the entity owner's sign-off — it is a membership change, not a "
                "mechanical one.",
            ))

    if not fired:
        results.append(_pass(
            "STRUCT-011", None,
            "no raw INNER JOINs a source another entity also reads"))
    return results


_SOURCE_PAIR_RE = re.compile(
    r"\{\{\s*source\(\s*['\"]([^'\"]+)['\"]\s*,\s*['\"]([^'\"]+)['\"]\s*\)\s*\}\}",
    re.I)
_INNER_JOIN_RE = re.compile(
    r"\bINNER\s+JOIN\s+(\{\{\s*source\(\s*['\"]([^'\"]+)['\"]\s*,\s*"
    r"['\"]([^'\"]+)['\"]\s*\)\s*\}\}|[A-Za-z_][A-Za-z0-9_.]*)", re.I)


def _source_tables_in(sql: str) -> set[str]:
    """Every ``source('x', 'y')`` table name a raw reads, normalised."""
    return {norm(m.group(2)) for m in _SOURCE_PAIR_RE.finditer(sql)}


def _inner_join_targets(sql: str) -> list[str]:
    """The table names an INNER JOIN reaches, as written.

    A ``source()`` target resolves to its table name; a bare identifier is
    returned as-is. A ``ref()`` target is not a source table, so it is skipped —
    a raw joining another raw is STRUCT-005's finding, not this one.
    """
    out: list[str] = []
    for m in _INNER_JOIN_RE.finditer(sql):
        if m.group(2) is not None:
            out.append(m.group(3))
        else:
            target = m.group(1)
            if target.lower().startswith("__mesa_ref_"):
                continue
            out.append(target)
    return out


# ── Wide-layer shape ───────────────────────────────────────────────────────
#
# The wide layer is generated, but it is still SQL on disk and these two checks
# have to read it. `Project.wide_sql` (S1B, D-6) is what makes that possible —
# before it existed both checks reported n_a on every project, so two checks
# were decorative.
#
# The shape a wide actually has is a star pass-through:
#
#     SELECT Orders.*, OrderMetrics.* EXCLUDE (ID)
#     FROM {{ ref('raw_order') }} AS Orders
#     JOIN {{ ref('order_metrics') }} AS OrderMetrics ON Orders.ID = OrderMetrics.ID
#
# So a check that only reads explicit column names sees nothing at all. The
# star has to be expanded through the raw it points at, which is why these
# helpers resolve `alias.*` to the raw's declared columns rather than trusting
# the wide's own text.

@dataclass(frozen=True)
class _WideShape:
    """What a wide model's terminal SELECT exposes, with stars expanded."""

    entity: str | None
    # Entities whose `SystemIds` struct reaches the output (via `alias.*` or an
    # explicit `alias.SystemIds`). Two or more is WIDE-001.
    system_ids_sources: tuple[str, ...]
    # Output column names, with `alias.*` expanded through the raw's columns.
    output_columns: tuple[str, ...]
    parsed: bool
    parse_error: str | None = None


def _raw_columns_by_entity(project: Project) -> dict[str, set[str]]:
    """``norm(entity) -> the column names its raw outputs``.

    Parses each raw once. This is called from the wide checks, and a project
    with N wides and M raws would otherwise re-parse every raw N times — on the
    CAO project (26 entities, 5 wides) that was 12 seconds per wide check.
    """
    out: dict[str, set[str]] = {}
    for e in project.entities:
        cols = _declared_columns(e.definition_sql or "")
        if cols:
            out[norm(e.entity_name)] = cols
    return out


def _wide_shape(project: Project, wide_name: str, sql: str,
                raw_cols: dict[str, set[str]] | None = None) -> _WideShape:
    """Read one wide model's terminal SELECT, expanding `alias.*` through raws.

    Never raises. Unparseable SQL comes back ``parsed=False`` and the checks
    report info "couldn't parse, not judged" — never a pass.

    ``raw_cols`` is the pre-parsed ``norm(entity) -> columns`` map. Pass it when
    shaping several wides so the raws are parsed once, not once per wide.
    """
    from mesa_core.validate.metric_shape import _substitute_jinja

    entity = entity_of_wide_model(wide_name)
    probe, mapping = _substitute_jinja(sql)

    try:
        import sqlglot
        from sqlglot import exp
        tree = sqlglot.parse_one(probe, read="duckdb")
    except Exception as exc:  # noqa: BLE001 — a parse failure is a finding, not a crash
        return _WideShape(entity, (), (), False, str(exc))

    select = tree if isinstance(tree, exp.Select) else tree.find(exp.Select)
    if select is None:
        return _WideShape(entity, (), (), False, "no SELECT found")

    # alias -> entity, from the terminal FROM/JOIN chain.
    alias_entity: dict[str, str] = {}
    for table in select.find_all(exp.Table):
        model = mapping.get(table.name, table.name)
        resolved = entity_of_raw_model(model) or entity_of_combiner_model(model)
        if resolved:
            alias_entity[(table.alias or table.name)] = resolved

    if raw_cols is None:
        raw_cols = _raw_columns_by_entity(project)
    system_sources: list[str] = []
    output: list[str] = []

    for projection in select.expressions:
        # `alias.*` — expand through the raw's declared columns.
        if isinstance(projection, exp.Column) and isinstance(projection.this, exp.Star):
            alias = projection.table
            ent = alias_entity.get(alias)
            if ent:
                cols = raw_cols.get(ent, set())
                if any(c.lower() == "systemids" for c in cols):
                    if ent not in system_sources:
                        system_sources.append(ent)
                output.extend(sorted(cols))
            continue

        # `alias.SystemIds` — an explicit struct reference.
        if isinstance(projection, exp.Column) and projection.name.lower() == "systemids":
            ent = alias_entity.get(projection.table)
            if ent and ent not in system_sources:
                system_sources.append(ent)
            continue

        name = projection.alias_or_name
        if name:
            output.append(name)

    return _WideShape(entity, tuple(system_sources), tuple(output), True)


def _wide_shapes(project: Project) -> list[tuple[str, _WideShape]]:
    """Shape every wide, parsing the raws once for the whole pass."""
    raw_cols = _raw_columns_by_entity(project)
    return [(name, _wide_shape(project, name, sql, raw_cols))
            for name, sql in sorted((project.wide_sql or {}).items())]


# ── WIDE-001: the same key in two structs of a wide ────────────────────────

def check_wide_duplicate_key(project: Project) -> list[CheckResult]:
    """WIDE-001 — the same key appears in two structs of one wide model.

    SPEC_114 §4.3. A wide that carries `SystemIds` from both sides of a join
    has two structs with the same member name, and a consumer reading
    `SystemIds.CustomerKey` gets whichever one the engine picks — silently, and
    differently on different engines.

    The wide's own entity is not a duplicate: `Orders.*` plus `OrderMetrics.*`
    is one struct, and that is the shape every generated wide has.
    """
    shapes = _wide_shapes(project)
    if not shapes:
        return [_n_a(
            "WIDE-001", None,
            "no wide-layer SQL loaded — not judged")]

    results: list[CheckResult] = []
    fired = False
    for name, shape in shapes:
        if not shape.parsed:
            results.append(_unparsed("WIDE-001", shape.entity, name,
                                     shape.parse_error))
            continue
        others = [e for e in shape.system_ids_sources if e != shape.entity]
        if len(shape.system_ids_sources) >= 2:
            fired = True
            results.append(_info(
                "WIDE-001", shape.entity,
                f"{name}: carries SystemIds from "
                f"{', '.join(shape.system_ids_sources)}",
                "two structs with the same member name means a consumer reading "
                "SystemIds.CustomerKey gets whichever one the engine picks — "
                "silently, and differently on different engines.",
                "keep one SystemIds on the wide (the anchor's) and expose the "
                "other entity's key under a distinct name, or resolve it in a "
                "view where the consumer's tool needs it.",
            ))
        elif others:
            fired = True
            results.append(_info(
                "WIDE-001", shape.entity,
                f"{name}: carries SystemIds from {', '.join(others)}",
                "the wide carries another entity's SystemIds alongside its own, "
                "so a consumer reading SystemIds.<Key> may get the wrong struct.",
                "keep the anchor's SystemIds and expose the other entity's key "
                "under a distinct name.",
            ))

    if not fired and not any(r.check_id == "WIDE-001" for r in results):
        results.append(_pass(
            "WIDE-001", None,
            "no wide carries two SystemIds structs"))
    return results


# ── WIDE-002: a wide packs another entity's resolved ID ────────────────────

def check_wide_packed_foreign_id(project: Project) -> list[CheckResult]:
    """WIDE-002 — case V15. A wide packs another entity's resolved ID.

    A wide carrying `CustomerID` (the hashed link) is the V1 shape surviving
    into the wide layer. The wide should carry the system key, and a view
    resolves it when a consumer's tool needs the ID.

    The star is expanded through the raw, so `Orders.*` on a raw that still
    outputs `CustomerID` is caught — that is exactly the zoo's state today, and
    a check that only read explicit column names would report it clean.
    """
    shapes = _wide_shapes(project)
    if not shapes:
        return [_n_a(
            "WIDE-002", None,
            "no wide-layer SQL loaded — not judged")]

    entity_names = {norm(e.entity_name) for e in project.entities}
    results: list[CheckResult] = []
    fired = False

    for name, shape in shapes:
        if not shape.parsed:
            results.append(_unparsed("WIDE-002", shape.entity, name,
                                     shape.parse_error))
            continue
        packed: list[str] = []
        for col in shape.output_columns:
            low = col.lower()
            if not low.endswith("id") or low == "id":
                continue
            stem = norm(col[:-2])
            # `<OtherEntity>ID` where OtherEntity is a loaded entity that isn't
            # this wide's own entity. `CustomerID` on the Order wide is the
            # hashed link to Customer — the V1 shape.
            if stem in entity_names and stem != norm(shape.entity or ""):
                if col not in packed:
                    packed.append(col)
        if packed:
            fired = True
            results.append(_warn(
                "WIDE-002", shape.entity,
                f"{name}: packs {', '.join(packed)} — another entity's resolved "
                f"ID",
                "a resolved ID in the wide is the V1 hashed link surviving into "
                "the consumer tier. It is a 44-character string the wide pays to "
                "carry, and it re-declares a relationship the raw layer already "
                "declares as a system key.",
                "drop the resolved ID from the wide and carry the system key. A "
                "view resolves the ID when a consumer's tool needs it.",
            ))

    if not fired and not any(r.check_id == "WIDE-002" for r in results):
        results.append(_pass(
            "WIDE-002", None,
            "no wide packs another entity's resolved ID"))
    return results


# ── VIEW-001: a view GROUP BYs a wide with no date predicate ───────────────

def check_view_group_by_no_date(project: Project) -> list[CheckResult]:
    """VIEW-001 — SPEC_114 §4.3. A view aggregates a wide with no date filter.

    A view that GROUP BYs a wide with no date predicate scans the whole wide on
    every read. On a warehouse that bills bytes scanned, that is the most
    expensive thing in the project and the easiest to fix.
    """
    results: list[CheckResult] = []
    fired = False

    for v in project.views:
        sql = v.definition_sql or ""
        if re.search(r"\bGROUP\s+BY\b", sql, re.I) and not _has_date_predicate(sql):
            fired = True
            results.append(_info(
                "VIEW-001", v.entity_name,
                f"{v.view_name}: GROUP BY with no date predicate",
                "a view that aggregates a wide with no date filter scans the "
                "whole wide on every read. On a warehouse that bills bytes "
                "scanned, that is the most expensive thing in the project.",
                "add a date predicate, or confirm the view is meant to be "
                "full-history and record why.",
            ))

    if not fired:
        results.append(_pass(
            "VIEW-001", None,
            "no view aggregates a wide without a date predicate"))
    return results


_DATE_WORDS = frozenset({
    "date", "dt", "time", "timestamp", "ts", "at", "day", "month", "year",
    "week", "quarter", "period", "datetime",
})
_DATE_FUNCS_RE = re.compile(
    r"\b(CURRENT_(DATE|TIMESTAMP)|GETDATE|SYSDATE|NOW|DATEADD|DATEDIFF|"
    r"DATE_TRUNC|DATE_SUB|DATE_ADD)\b", re.I)
_WHERE_RE = re.compile(
    r"\bWHERE\b(.*?)(?=\bGROUP\s+BY\b|\bHAVING\b|\bORDER\s+BY\b|\bQUALIFY\b|"
    r"\bLIMIT\b|$)", re.I | re.S)


def _identifier_words(identifier: str) -> list[str]:
    """``LoadedAt`` -> [loaded, at]; ``order_date`` -> [order, date]."""
    spaced = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", identifier)
    return [w.lower() for w in re.split(r"[^A-Za-z0-9]+", spaced) if w]


def _has_date_predicate(sql: str) -> bool:
    """True when a WHERE clause filters on something that is a date or time.

    A column counts when its LAST word is a date word (``LoadedAt``,
    ``order_date``, ``fiscal_year``) — not when a date word appears anywhere in
    it, which would let ``day_count`` or ``candidate`` pass as a filter. String
    literals and comments are dropped first so a quoted word can't match.
    """
    text = re.sub(r"--[^\n]*", " ", sql)
    text = re.sub(r"'(?:[^']|'')*'", "''", text)
    for m in _WHERE_RE.finditer(text):
        clause = m.group(1)
        if _DATE_FUNCS_RE.search(clause):
            return True
        for ident in re.findall(r"[A-Za-z_][A-Za-z0-9_]*", clause):
            words = _identifier_words(ident)
            if words and words[-1] in _DATE_WORDS:
                return True
    return False


# ── TEST-001: a yml test names a column the model no longer outputs ────────

def check_test_column_exists(project: Project) -> list[CheckResult]:
    """TEST-001 — case V19. A yml test names a column the SQL doesn't output.

    This is the failure the zoo has today: `schema.yml` declares `customer_id`
    on `raw_customer`, and the raw outputs `ID`. The test fails at build time
    with a binder error, which reads like a data problem and is actually a
    stale declaration.
    """
    results: list[CheckResult] = []
    fired = False
    judged = 0

    for e in project.entities:
        sql = e.definition_sql or ""
        declared = _declared_columns(sql)
        if not declared or "*" in declared:
            # Can't tell what the raw outputs (unparseable, or a star) — not
            # judged, rather than reporting every declared column as missing.
            continue
        declared_lower = {d.lower() for d in declared}
        cols = _sidecar_columns(project, e.entity_name)
        if not cols:
            continue
        judged += 1
        for col in cols:
            if col.lower() not in declared_lower:
                fired = True
                results.append(_warn(
                    "TEST-001", e.entity_name,
                    f"sidecar declares column '{col}' but the raw doesn't "
                    f"output it (outputs: {', '.join(sorted(declared)[:6])}...)",
                    "a yml test on a column the model doesn't output fails at "
                    "build time with a binder error, which reads like a data "
                    "problem and is actually a stale declaration.",
                    "update the sidecar to the columns the raw actually "
                    "outputs, or add the column back to the raw.",
                ))

    if not fired:
        if judged:
            results.append(_pass(
                "TEST-001", None,
                f"every sidecar column exists on its model ({judged} checked)"))
        else:
            results.append(_n_a(
                "TEST-001", None,
                "no yml sidecar columns to compare — not judged"))
    return results


def _declared_columns(sql: str) -> set[str]:
    """Column names a raw's SELECT list produces."""
    from mesa_core.validate.metric_shape import _substitute_jinja
    probe, _ = _substitute_jinja(sql)
    try:
        import sqlglot
        from sqlglot import exp
        tree = sqlglot.parse_one(probe, read="duckdb")
    except Exception:  # noqa: BLE001
        return set()
    select = tree if isinstance(tree, exp.Select) else tree.find(exp.Select)
    if select is None:
        return set()
    out: set[str] = set()
    for projection in select.expressions:
        name = projection.alias_or_name
        if name:
            out.add(name)
    return out


def _sidecar_columns(project: Project, entity_name: str) -> list[str]:
    """Columns the yml sidecars declare for an entity's raw model(s)."""
    out: list[str] = []
    for model, cols in (project.sidecar_columns or {}).items():
        if entity_of_raw_model(model) == norm(entity_name):
            out.extend(cols)
    return out


# ── Registry ────────────────────────────────────────────────────────────────

RAW_BOUNDARY_CHECKS = [
    check_metric_terminal_cross_entity,
    check_metric_system_ids_in_output,
    check_metric_join_key_declared,
    check_metric_multi_entity_cte,
    check_metric_scalar_cte,
    check_raw_cross_entity_join,
    check_entity_unconsumed,
    check_raw_unused_column,
    check_raw_foreign_hash,
    check_raw_duplicate_key,
    check_raw_key_wrapped,
    check_raw_inner_join_shared_source,
    check_raw_foreign_key_component,
    check_wide_duplicate_key,
    check_wide_packed_foreign_id,
    check_view_group_by_no_date,
    check_test_column_exists,
]
