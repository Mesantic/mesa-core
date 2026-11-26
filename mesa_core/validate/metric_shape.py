# ------------------------------------------------------------------------
# mesa-core (c) 2026 Mesantic LLC. MIT License (see LICENSE).
# MESA(tm) and Mesantic(tm) are trademarks of Mesantic LLC.
# ------------------------------------------------------------------------
"""metric_shape.py — read a metric's SQL structure, not its text.

SPEC_117 S1B. The scorecard used to decide whether a metric crossed the entity
boundary by asking ``ref.endswith("Raw")``. That question cannot tell these two
apart:

    -- V1: resolves Customer at build time, joins a 44-character hash
    FROM raw_customer AS Customer
    LEFT JOIN raw_order AS Orders ON Customer.ID = Orders.CustomerID

    -- V2: carries the system key, joins it in a CTE
    WITH OrderByCustomer AS (
      SELECT Orders.SystemIds.CustomerKey AS CustomerKey, COUNT(*) AS n
      FROM raw_order AS Orders GROUP BY 1
    )
    SELECT Customer.ID, OrderByCustomer.n
    FROM raw_customer AS Customer
    LEFT JOIN OrderByCustomer
      ON OrderByCustomer.CustomerKey = Customer.SystemIds.CustomerKey

Both contain ``ref('raw_order')``. Only one is a violation. Telling them apart
needs the shape of the query — where the second entity sits, what the terminal
join is on, whether the key leaks into the output — and that is what this module
returns.

**It never raises.** A metric sqlglot can't parse comes back with
``parsed=False`` and a reason. A check that receives ``parsed=False`` reports
``info`` "couldn't parse, not judged" — never a pass. A silent pass on
unparseable SQL is how a gate stops being a gate.

Pure: no file, network, DB or clock. sqlglot is the only dependency, and it is
already pinned for the combiner.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from mesa_core.naming import entity_of_raw_model, norm

try:
    import sqlglot
    from sqlglot import exp as _exp
    _SQLGLOT_AVAILABLE = True
except ImportError:  # pragma: no cover — sqlglot is a pinned dependency
    _SQLGLOT_AVAILABLE = False


__all__ = [
    "MetricShape",
    "CteShape",
    "Relation",
    "analyze_metric_shape",
    "normalize_dialect",
]


# ── Jinja handling ──────────────────────────────────────────────────────────
#
# Each ref() becomes a UNIQUE identifier, not one shared placeholder. The
# combiner uses a single placeholder because it only asks "is there a division";
# this module has to know *which* model each relation came from, so the mapping
# has to survive the parse.

_REF_RE = re.compile(r"\{\{\s*ref\(\s*['\"]([^'\"]+)['\"]\s*\)\s*\}\}")
_SOURCE_RE = re.compile(
    r"\{\{\s*source\(\s*['\"]([^'\"]+)['\"]\s*,\s*['\"]([^'\"]+)['\"]\s*\)\s*\}\}")
_ANY_JINJA_RE = re.compile(r"\{\{.*?\}\}", re.DOTALL)

_REF_PREFIX = "__mesa_ref_"
_SRC_PREFIX = "__mesa_src_"


def _substitute_jinja(sql: str) -> tuple[str, dict[str, str]]:
    """Replace ref()/source() with unique identifiers. Returns (sql, mapping).

    The mapping is identifier -> the model name the author wrote, so a parsed
    relation can be traced back to ``raw_order`` rather than to a placeholder.
    """
    mapping: dict[str, str] = {}
    counter = {"n": 0}

    def _ref(m: re.Match) -> str:
        ident = f"{_REF_PREFIX}{counter['n']}__"
        counter["n"] += 1
        mapping[ident] = m.group(1)
        return ident

    def _src(m: re.Match) -> str:
        ident = f"{_SRC_PREFIX}{counter['n']}__"
        counter["n"] += 1
        mapping[ident] = f"{m.group(1)}.{m.group(2)}"
        return ident

    sql = _SOURCE_RE.sub(_src, sql)
    sql = _REF_RE.sub(_ref, sql)
    # Anything left (a macro, a var) becomes an opaque identifier so the parse
    # can still succeed. It resolves to no entity, which is the honest answer.
    sql = _ANY_JINJA_RE.sub("__mesa_jinja__", sql)
    return sql, mapping


# ── Dialect names ───────────────────────────────────────────────────────────
#
# mesa-core speaks the governance repo's warehouse names; sqlglot speaks its own.
# A wrong dialect doesn't fail loudly — it parses the SQL as something else and
# returns a shape that is quietly wrong. So the mapping is explicit and an
# unknown name falls back to the generic dialect with that fact recorded.

_DIALECTS = {
    "snowflake": "snowflake",
    "bigquery": "bigquery",
    "redshift": "redshift",
    "duckdb": "duckdb",
    "synapse": "tsql",
    "azuresqldatabase": "tsql",
    "azure sql database": "tsql",
    "tsql": "tsql",
    "postgres": "postgres",
    "postgresql": "postgres",
}


def normalize_dialect(warehouse: str | None) -> str:
    """Map a mesa-core warehouse name to a sqlglot dialect."""
    if not warehouse:
        return ""
    return _DIALECTS.get(warehouse.strip().lower(), "")


# ── The shape ───────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class Relation:
    """One model a query reads, resolved back to its entity where possible."""

    model: str                 # the name the author wrote: "raw_order"
    entity: str | None         # resolved entity, normalised: "order"
    alias: str | None          # the alias in the query: "Orders"
    is_cte: bool = False       # True when this names a CTE, not a model


@dataclass(frozen=True)
class CteShape:
    """One CTE, and the facts a check needs about it."""

    name: str
    relations: tuple[Relation, ...]
    has_group_by: bool
    has_aggregate: bool
    # A scalar CTE aggregates, has no GROUP BY, and carries no key the anchor
    # could join on. That is the C5 shape — a global scalar like "latest order
    # date in the dataset" — and it is allowed (METRIC-005, info).
    is_scalar: bool
    # ``(entity, key)`` for every ``<alias>.SystemIds.<Key>`` the CTE reads.
    # ``entity`` is the normalised entity the alias resolves to, or None when it
    # can't be told. METRIC-003 compares each pair to what that entity's raw
    # actually declares.
    system_id_reads: tuple[tuple[str | None, str], ...] = ()


@dataclass(frozen=True)
class MetricShape:
    """Everything the metric checks need, read off the parsed query.

    ``parsed=False`` means sqlglot could not read the SQL. Every other field is
    then empty, and a check must report ``info`` rather than a pass.
    """

    parsed: bool
    parse_error: str | None = None

    # Relations in the terminal FROM/JOIN, with CTE names excluded. This is the
    # list that answers "does the anchor's raw stand alone in the FROM".
    terminal_relations: tuple[Relation, ...] = ()
    ctes: tuple[CteShape, ...] = ()

    # Non-anchor entities, split by where they appear. The split is the whole
    # point: in the terminal FROM is a violation, inside a CTE is the rule.
    other_entities_terminal: tuple[str, ...] = ()
    other_entities_in_ctes: tuple[str, ...] = ()
    # The subset of ``other_entities_terminal`` that is only reachable through a
    # derived table or a SELECT-list subquery. A subquery in the terminal is the
    # same read as a join in the terminal, wrapped in parentheses.
    other_entities_in_subqueries: tuple[str, ...] = ()

    output_columns: tuple[str, ...] = ()
    # Output columns that expose a SystemIds path. The key is a join key, never
    # a business column (METRIC-002).
    system_ids_in_output: tuple[str, ...] = ()

    # (left, right) column pairs from terminal ON clauses that are plain key
    # equality. Anything in a terminal ON that is NOT one of these is a filter
    # in the wrong place (METRIC-001).
    terminal_join_keys: tuple[tuple[str, str], ...] = ()
    terminal_on_filters: tuple[str, ...] = ()

    scalar_ctes: tuple[str, ...] = ()
    # CTEs that read 2+ non-anchor entities (C6, D-3 — allowed, info).
    multi_entity_ctes: tuple[str, ...] = ()

    def entity_names(self) -> tuple[str, ...]:
        """Every non-anchor entity this metric reads, wherever it appears."""
        seen: list[str] = []
        for e in self.other_entities_terminal + self.other_entities_in_ctes:
            if e not in seen:
                seen.append(e)
        return tuple(seen)


# ── Parsing helpers ─────────────────────────────────────────────────────────

def _table_relations(select, mapping: dict[str, str],
                     cte_names: set[str]) -> tuple[Relation, ...]:
    """The relations in one SELECT's FROM and JOINs, in order.

    sqlglot stores the FROM clause under the arg key ``from_`` — with a trailing
    underscore, because ``from`` is a Python keyword. Reading ``from`` returns
    None on every query, which silently reports every metric as having no
    terminal relation at all.
    """
    out: list[Relation] = []
    nodes = []
    from_ = select.args.get("from_")
    if from_ is not None:
        nodes.append(from_.this)
    for join in select.args.get("joins") or []:
        nodes.append(join.this)

    for node in nodes:
        if node is None:
            continue
        if isinstance(node, _exp.Table):
            raw_name = node.name
            alias = node.alias or None
            if raw_name in cte_names:
                out.append(Relation(model=raw_name, entity=None,
                                    alias=alias, is_cte=True))
                continue
            model = mapping.get(raw_name, raw_name)
            out.append(Relation(
                model=model,
                entity=entity_of_raw_model(model),
                alias=alias,
            ))
        elif isinstance(node, _exp.Subquery):
            # A derived table. Kept opaque in the FROM/JOIN list so
            # ``terminal_relations`` stays the direct chain; what it reads is
            # picked up separately by ``_nested_relations``.
            out.append(Relation(model="<subquery>", entity=None,
                                alias=node.alias or None))
    return tuple(out)


def _nested_relations(select, mapping: dict[str, str],
                      cte_names: set[str]) -> tuple[Relation, ...]:
    """Every model the terminal query reads, at any depth, outside its WITH.

    ``_table_relations`` only sees the FROM and JOIN chain, so
    ``LEFT JOIN (SELECT ... FROM raw_order GROUP BY ...) x`` showed up as an
    opaque ``<subquery>`` and the second entity was never counted — a V1 metric
    passed METRIC-001. This walks every table node in the terminal (derived
    tables, scalar subqueries in the SELECT list, EXISTS), skipping the WITH
    clause, because a CTE body is where a second entity is *supposed* to be.
    """
    probe = select.copy()
    probe.set("with_", None)
    out: list[Relation] = []
    for table in probe.find_all(_exp.Table):
        raw_name = table.name
        if not raw_name or raw_name in cte_names:
            continue
        model = mapping.get(raw_name, raw_name)
        out.append(Relation(model=model, entity=entity_of_raw_model(model),
                            alias=table.alias or None))
    return tuple(out)


_SYSTEM_IDS_READ_RE = re.compile(
    r"\b([A-Za-z_][A-Za-z0-9_]*)\.SystemIds(?:\.|:|_)([A-Za-z_][A-Za-z0-9_]*)")


def _cte_system_id_reads(body, rels: tuple[Relation, ...]
                         ) -> tuple[tuple[str | None, str], ...]:
    """``(entity, key)`` for each ``alias.SystemIds.Key`` a CTE body reads.

    Read off the body's SQL text, not the AST, for the same reason as
    ``_system_ids_in_output``: the path is spelled three ways across warehouses.
    """
    by_alias = {r.alias: r.entity for r in rels if r.alias}
    by_alias.update({r.model: r.entity for r in rels})
    only = rels[0].entity if len(rels) == 1 else None
    out: list[tuple[str | None, str]] = []
    for alias, key in _SYSTEM_IDS_READ_RE.findall(body.sql(dialect="")):
        pair = (by_alias.get(alias, only), key)
        if pair not in out:
            out.append(pair)
    return tuple(out)


def _has_group_by(select) -> bool:
    return select.args.get("group") is not None


def _has_aggregate(select) -> bool:
    for node in select.walk():
        if isinstance(node, _exp.AggFunc):
            return True
    return False


def _column_ref(col) -> str:
    """``Orders.SystemIds.CustomerKey`` -> the dotted path as written."""
    return col.sql(dialect="")


# Wrappers that don't change what a value *is* — a cast to the key's own type,
# or the VARIANT extraction that reads a key out of a struct. A join key on
# either side of one of these is still a key equality, not a filter.
_TRANSPARENT_KEY_WRAPPERS = (_exp.Cast, _exp.TryCast)


def _as_key_column(node):
    """The column a join-key expression resolves to, or ``None``.

    A Snowflake system-key read is ``Customer.SystemIds:CustomerKey::VARCHAR``,
    which sqlglot parses as ``Cast(JSONExtract(Column))`` — not a bare
    ``Column``. Requiring a bare column on both sides of the ``=`` therefore
    classified every correct Snowflake V2 join as a filter, and METRIC-001
    fired on the exact shape the spec requires.

    So unwrap the transparent wrappers first: a cast, and the JSON/VARIANT
    extraction that reads a key out of a struct. What's left has to be a
    column for this to be a key equality.
    """
    while node is not None:
        if isinstance(node, _TRANSPARENT_KEY_WRAPPERS):
            node = node.this
            continue
        if isinstance(node, _exp.JSONExtract):
            node = node.this
            continue
        break
    return node if isinstance(node, _exp.Column) else None


def _split_conjuncts(node) -> list:
    """Flatten ``a AND b AND c`` into [a, b, c]."""
    if node is None:
        return []
    if isinstance(node, _exp.And):
        return _split_conjuncts(node.this) + _split_conjuncts(node.expression)
    return [node]


def _is_key_equality(node) -> bool:
    """True when the conjunct is ``<column> = <column>``.

    A literal on either side is a filter, not a join key: ``ON a.k = b.k AND
    b.segment = 'X'`` has one key equality and one filter, and the filter is
    the thing METRIC-001 exists to catch.

    A cast or a VARIANT extraction around a column is transparent — see
    :func:`_as_key_column`. Without that, every Snowflake key read
    (``A.SystemIds:K::VARCHAR``) reads as a filter.
    """
    if not isinstance(node, _exp.EQ):
        return False
    return (_as_key_column(node.this) is not None
            and _as_key_column(node.expression) is not None)


def _terminal_join_facts(select) -> tuple[tuple[tuple[str, str], ...],
                                          tuple[str, ...]]:
    """Split every terminal ON clause into key equalities and filters."""
    keys: list[tuple[str, str]] = []
    filters: list[str] = []
    for join in select.args.get("joins") or []:
        on = join.args.get("on")
        if on is None:
            continue
        for conjunct in _split_conjuncts(on):
            if _is_key_equality(conjunct):
                keys.append((_column_ref(conjunct.this),
                             _column_ref(conjunct.expression)))
            else:
                filters.append(conjunct.sql(dialect=""))
    return tuple(keys), tuple(filters)


def _output_columns(select) -> tuple[str, ...]:
    out: list[str] = []
    for projection in select.expressions:
        name = projection.alias_or_name
        if name:
            out.append(name)
    return tuple(out)


def _system_ids_in_output(select) -> tuple[str, ...]:
    """Output columns that expose a SystemIds path.

    Read off the projection's own SQL rather than the AST: the path is spelled
    differently on every warehouse (``A.SystemIds.K``, ``A.SystemIds:K::NUMBER``,
    ``A.SystemIds_K``) and a text check catches all three without a per-dialect
    walker.
    """
    out: list[str] = []
    for projection in select.expressions:
        text = projection.sql(dialect="")
        if "SystemIds" in text:
            out.append(projection.alias_or_name or text)
    return tuple(out)


# ── Entry point ─────────────────────────────────────────────────────────────

def analyze_metric_shape(sql: str, anchor: str, dialect: str = "",
                         entity_names: tuple[str, ...] = ()) -> MetricShape:
    """Read a metric's structure. Never raises.

    Args:
        sql: the metric's SQL, Jinja and all.
        anchor: the entity this metric belongs to, normalised or not — it is
            normalised here, so ``Customer`` and ``customer`` both work.
        dialect: a mesa-core warehouse name or a sqlglot dialect. Unknown names
            fall back to the generic dialect.
        entity_names: every entity in the project. Used only to recognise a
            relation as an entity when its model name doesn't say so; the
            ``ref()`` name is the primary signal.

    Returns:
        A :class:`MetricShape`. ``parsed=False`` with a reason when sqlglot
        could not read the SQL — the caller must report that as ``info``, never
        as a pass.
    """
    if not _SQLGLOT_AVAILABLE:  # pragma: no cover — sqlglot is pinned
        return MetricShape(parsed=False, parse_error="sqlglot not installed")

    if not (sql or "").strip():
        return MetricShape(parsed=False, parse_error="empty SQL")

    probe, mapping = _substitute_jinja(sql)
    read = normalize_dialect(dialect)

    try:
        tree = sqlglot.parse_one(probe, read=read or None)
    except Exception as exc:  # noqa: BLE001 — any parse failure is one signal
        return MetricShape(parsed=False,
                           parse_error=f"{type(exc).__name__}: {exc}")

    if tree is None:
        return MetricShape(parsed=False, parse_error="empty parse result")

    terminal = tree if isinstance(tree, _exp.Select) else tree.find(_exp.Select)
    if terminal is None:
        return MetricShape(parsed=False, parse_error="no SELECT found")

    anchor_norm = norm(anchor)
    known = {norm(e) for e in entity_names}

    # CTEs first, so the terminal's FROM can tell a CTE name from a model.
    #
    # sqlglot stores the WITH clause under `with_` — trailing underscore, same
    # as `from_`, because `with` is a Python keyword. Reading `with` returns
    # None on every query, which silently reports every metric as having no
    # CTEs at all — and that is the failure mode that matters here, because a
    # V2 metric with no visible CTEs looks exactly like a V1 metric.
    cte_shapes: list[CteShape] = []
    cte_names: set[str] = set()
    with_ = terminal.args.get("with_")
    if with_ is not None:
        for cte in with_.expressions:
            name = cte.alias
            cte_names.add(name)
            body = cte.this
            if not isinstance(body, _exp.Select):
                body = body.find(_exp.Select) if body is not None else None
            if body is None:
                cte_shapes.append(CteShape(
                    name=name, relations=(), has_group_by=False,
                    has_aggregate=False, is_scalar=False))
                continue
            rels = _table_relations(body, mapping, cte_names)
            has_group = _has_group_by(body)
            has_agg = _has_aggregate(body)
            reads_other = any(
                r.entity and r.entity != anchor_norm for r in rels)
            cte_shapes.append(CteShape(
                name=name,
                relations=rels,
                has_group_by=has_group,
                has_aggregate=has_agg,
                # Scalar: aggregates, no GROUP BY, and reads another entity.
                # That is the C5 shape — a global scalar with no key to join on.
                is_scalar=has_agg and not has_group and reads_other,
                system_id_reads=_cte_system_id_reads(body, rels),
            ))

    terminal_rels = _table_relations(terminal, mapping, cte_names)

    def _is_other(rel: Relation) -> bool:
        if rel.is_cte or not rel.entity:
            return False
        return rel.entity != anchor_norm

    # Direct FROM/JOIN reads first, then anything only a subquery reaches.
    other_terminal: list[str] = []
    for rel in terminal_rels:
        if _is_other(rel) and rel.entity not in other_terminal:
            other_terminal.append(rel.entity)
    other_subquery: list[str] = []
    for rel in _nested_relations(terminal, mapping, cte_names):
        if _is_other(rel) and rel.entity not in other_terminal:
            other_terminal.append(rel.entity)
            other_subquery.append(rel.entity)

    other_ctes: list[str] = []
    for cte in cte_shapes:
        for rel in cte.relations:
            if _is_other(rel) and rel.entity not in other_ctes:
                other_ctes.append(rel.entity)

    scalar_ctes = tuple(c.name for c in cte_shapes if c.is_scalar)
    multi_entity_ctes = tuple(
        c.name for c in cte_shapes
        if len({r.entity for r in c.relations if _is_other(r)}) >= 2
    )

    join_keys, on_filters = _terminal_join_facts(terminal)

    return MetricShape(
        parsed=True,
        terminal_relations=terminal_rels,
        ctes=tuple(cte_shapes),
        other_entities_terminal=tuple(other_terminal),
        other_entities_in_ctes=tuple(other_ctes),
        other_entities_in_subqueries=tuple(other_subquery),
        output_columns=_output_columns(terminal),
        system_ids_in_output=_system_ids_in_output(terminal),
        terminal_join_keys=join_keys,
        terminal_on_filters=on_filters,
        scalar_ctes=scalar_ctes,
        multi_entity_ctes=multi_entity_ctes,
    )
