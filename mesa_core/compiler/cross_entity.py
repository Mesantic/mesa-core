# ------------------------------------------------------------------------
# mesa-core (c) 2026 Mesantic LLC. MIT License (see LICENSE).
# MESA(tm) and Mesantic(tm) are trademarks of Mesantic LLC.
# ------------------------------------------------------------------------
"""cross_entity.py — the V2 composers (SPEC_117 S1F).

The rule these functions write SQL for, in the words the tools use everywhere:

    A raw model carries another entity's system key as-is, inside `SystemIds`,
    and nothing else. If a metric needs the other entity, it reads it through a
    `WITH` CTE that filters or aggregates it down to the anchor's grain, then
    joins on a system key both entities carry. The anchor's raw is the only
    thing in the terminal `FROM`; the filter lives inside the CTE, not in the
    `ON` clause; and the system key never shows up in the metric's two output
    columns.

**Pure.** No file, network, DB or clock. Every function returns a string and
raises `ValueError` on a shape that would produce wrong SQL — an empty key dict,
a Snowflake key read with no type. A composer that silently emits a broken
metric is worse than one that refuses.

**Why this module exists rather than a copy in the product.** SPEC_117 G1 says
`api/services/system_keys.py` "imports `mesa_core` composers; never
re-implements them, per `CONTRIBUTING.md` 'No forked validation logic'". The
governance API and the CLI both need to emit the same `SystemIds` struct and the
same CTE shape, and two copies drift. This is the one copy.

The dialect table is ported from the benchmark harness (`harness/dialect.py`
`sysids` and `sk`), which is where the shapes were measured, with BigQuery,
Redshift and the flat T-SQL form added.
"""
from __future__ import annotations

from mesa_core.warehouses import (
    AZURE_SQL_DATABASE,
    BIGQUERY,
    DUCKDB,
    REDSHIFT,
    SNOWFLAKE,
    SYNAPSE,
    normalize_warehouse,
)

__all__ = [
    "system_ids_items",
    "system_key_read",
    "system_ids_column_names",
    "safe_alias",
    "compose_child_aggregate_metric",
    "compose_filtered_flag_metric",
    "compose_global_scalar_metric",
    "SYSTEM_IDS_ALIAS",
    "FLAT_KEY_PREFIX",
]

#: The struct column every raw carries its system keys in.
SYSTEM_IDS_ALIAS = "SystemIds"

#: The flat fallback for warehouses with no nested type: `SystemIds_CustomerKey`.
FLAT_KEY_PREFIX = "SystemIds_"

#: Warehouses with no native nested type. They carry keys as flat columns.
_FLAT_WAREHOUSES = frozenset({SYNAPSE, AZURE_SQL_DATABASE})

#: Words that cannot be a bare table alias. A reserved word parses under
#: sqlglot but the engine rejects it: `FROM {{ ref('raw_order') }} AS Order`
#: is a Parser Error in DuckDB, and `Order` is the commonest entity name in
#: the product. The list is the reserved words that are also plausible entity
#: names — a full SQL keyword list would be noise.
_RESERVED_ALIASES = frozenset({
    "order", "group", "table", "select", "from", "where", "join", "left",
    "right", "inner", "outer", "full", "cross", "union", "all", "any",
    "and", "or", "not", "null", "case", "when", "then", "else", "end",
    "user", "current", "session", "column", "row", "rows", "range",
    "partition", "over", "window", "filter", "having", "limit", "offset",
    "insert", "update", "delete", "create", "drop", "alter", "index",
    "view", "schema", "database", "primary", "foreign", "key", "check",
    "default", "values", "set", "into", "as", "on", "using", "distinct",
    "between", "like", "in", "is", "exists", "cast", "interval", "date",
    "time", "timestamp", "year", "month", "day", "hour", "minute", "second",
})


def safe_alias(entity_name: str) -> str:
    """A table alias from an entity name that no engine will reject.

    ``Order`` -> ``OrderTbl``. The entity name is used as-is unless it is a
    reserved word, because a bare ``AS Order`` is a Parser Error in DuckDB and
    ``Order`` is the commonest entity name in the product.

    Pluralising was the first attempt and it was worse: it produced CTE names
    like ``OrdersByCustomers``, and the alias is also the prefix in
    ``<alias>.ID``, so a plural alias made the identity column read as
    ``Customers.ID`` on a metric whose anchor is one Customer. A suffix keeps
    the name singular and readable while staying legal.
    """
    name = (entity_name or "").strip()
    if not name:
        return "Related"
    if name.lower() in _RESERVED_ALIASES:
        return f"{name}Tbl"
    return name


def system_ids_column_names(dialect: str, keys: dict[str, str]) -> list[str]:
    """The output column names a ``SystemIds`` emission produces.

    A struct warehouse produces one column, ``SystemIds``. A flat warehouse
    produces one per key, ``SystemIds_<Key>``. A caller needs this to build a
    draft's column list without re-deriving the rule.
    """
    if not keys:
        raise ValueError(
            "system_ids_column_names: a SystemIds struct needs at least one key."
        )
    if _canonical(dialect) in _FLAT_WAREHOUSES:
        return [f"{FLAT_KEY_PREFIX}{name}" for name in keys]
    return [SYSTEM_IDS_ALIAS]

#: CTE names an engine will reject. `ASOF` is a DuckDB keyword (the ASOF JOIN),
#: so `WITH AsOf AS (...)` is a Parser Error there — and DuckDB is the engine the
#: zoo gate runs on. SPEC_117's appendix spells the scalar CTE `AsOf`; that
#: spelling does not run, so the default here is `AsOfValue`.
_RESERVED_CTE_NAMES = frozenset({"asof", "order", "group", "table", "select",
                                 "from", "where", "join", "union", "window"})


def _canonical(dialect: str) -> str:
    """Normalise a dialect name, or raise ``ValueError`` with a useful message.

    ``normalize_warehouse`` raises ``UnknownWarehouseError`` (a ``ValueError``
    subclass). Re-raised as a plain ``ValueError`` so a caller that only knows
    about ``ValueError`` still catches it, and so the message names this module
    rather than the warehouse registry.
    """
    try:
        return normalize_warehouse(dialect)
    except ValueError as exc:
        raise ValueError(
            f"cross_entity: unknown dialect {dialect!r}. "
            f"Pass a MESA warehouse name (Snowflake, BigQuery, Redshift, "
            f"Synapse, AzureSQLDatabase, DuckDB) or an accepted alias."
        ) from exc


def _is_flat(dialect: str) -> bool:
    return _canonical(dialect) in _FLAT_WAREHOUSES


def _check_keys(keys: dict[str, str]) -> None:
    """A SystemIds with no keys is a bug, not an empty struct."""
    if not keys:
        raise ValueError(
            "cross_entity: a SystemIds struct needs at least one key. "
            "An empty struct carries nothing, so the later join has nothing "
            "to match on — pass the keys the entity actually carries."
        )
    for name, expr in keys.items():
        if not isinstance(name, str) or not name.strip():
            raise ValueError(
                f"cross_entity: system key name must be a non-empty string, "
                f"got {name!r}."
            )
        if not isinstance(expr, str) or not expr.strip():
            raise ValueError(
                f"cross_entity: system key {name!r} has an empty expression. "
                f"A key is carried as-is from a source column — pass the "
                f"column reference."
            )


# ── The struct literal ─────────────────────────────────────────────────────

def system_ids_items(dialect: str, keys: dict[str, str]) -> str:
    """The ``AS SystemIds`` expression, or the flat select items.

    Keys are carried **as-is** — never hashed, never wrapped in a function.
    Wrapping a key means the value in the struct no longer equals the value in
    the source, so a later join on it silently matches nothing (STRUCT-010).

    Args:
        dialect: A MESA warehouse name or accepted alias.
        keys: ``{key_name: source_expression}``, e.g.
            ``{"CustomerKey": "Orders.o_custkey"}``.

    Returns:
        For a warehouse with a nested type, the expression to alias:
        ``{'CustomerKey': Orders.o_custkey}`` (DuckDB),
        ``OBJECT_CONSTRUCT_KEEP_NULL('CustomerKey', Orders.o_custkey)``
        (Snowflake), ``STRUCT(Orders.o_custkey AS CustomerKey)`` (BigQuery),
        ``OBJECT('CustomerKey', Orders.o_custkey)`` (Redshift).

        For a flat warehouse (Synapse, Azure SQL Database), the comma-separated
        select items instead — there is no struct to alias:
        ``Orders.o_custkey AS SystemIds_CustomerKey``.

    Raises:
        ValueError: on an empty or malformed key dict, or an unknown dialect.
    """
    _check_keys(keys)
    canonical = _canonical(dialect)

    if canonical in _FLAT_WAREHOUSES:
        return ", ".join(
            f"{expr} AS {FLAT_KEY_PREFIX}{name}" for name, expr in keys.items()
        )

    if canonical == DUCKDB:
        body = ", ".join(f"'{name}': {expr}" for name, expr in keys.items())
        return "{" + body + "}"

    if canonical == SNOWFLAKE:
        parts: list[str] = []
        for name, expr in keys.items():
            parts.extend([f"'{name}'", expr])
        return "OBJECT_CONSTRUCT_KEEP_NULL(" + ", ".join(parts) + ")"

    if canonical == BIGQUERY:
        body = ", ".join(f"{expr} AS {name}" for name, expr in keys.items())
        return "STRUCT(" + body + ")"

    if canonical == REDSHIFT:
        # Redshift's SUPER type has no struct constructor; OBJECT() is the
        # documented way to build a keyed object.
        parts = []
        for name, expr in keys.items():
            parts.extend([f"'{name}'", expr])
        return "OBJECT(" + ", ".join(parts) + ")"

    # Unreachable — _canonical only returns the six names above.
    raise ValueError(f"cross_entity: no SystemIds form for {canonical!r}.")


# ── Reading one key back out ───────────────────────────────────────────────

def system_key_read(dialect: str, alias: str, key: str,
                    type_: str | None = None) -> str:
    """Read one system key out of a struct at join time.

    Args:
        dialect: A MESA warehouse name or accepted alias.
        alias: The table alias the struct is on, e.g. ``"Orders"``.
        key: The key name inside the struct, e.g. ``"CustomerKey"``.
        type_: The cast type. **Required for Snowflake**, because a VARIANT
            read needs one — ``Orders.SystemIds:CustomerKey::VARCHAR``. Ignored
            on the other warehouses, where the read is already typed.

    Returns:
        ``Orders.SystemIds.CustomerKey`` (DuckDB, BigQuery, Redshift),
        ``Orders.SystemIds:CustomerKey::VARCHAR`` (Snowflake), or
        ``Orders.SystemIds_CustomerKey`` (Synapse, Azure SQL Database).

    Raises:
        ValueError: on an unknown dialect, an empty alias or key, or a
            Snowflake read with no ``type_``.
    """
    canonical = _canonical(dialect)
    if not isinstance(alias, str) or not alias.strip():
        raise ValueError("cross_entity: system_key_read needs a table alias.")
    if not isinstance(key, str) or not key.strip():
        raise ValueError("cross_entity: system_key_read needs a key name.")

    if canonical in _FLAT_WAREHOUSES:
        return f"{alias}.{FLAT_KEY_PREFIX}{key}"

    if canonical == SNOWFLAKE:
        if not type_:
            raise ValueError(
                "cross_entity: a Snowflake system-key read needs a type. "
                "SystemIds is VARIANT, so the read has to be cast — pass "
                "type_='VARCHAR' (or the key's real type). Without it the "
                "join compares a VARIANT to a VARCHAR and matches nothing."
            )
        return f"{alias}.{SYSTEM_IDS_ALIAS}:{key}::{type_}"

    return f"{alias}.{SYSTEM_IDS_ALIAS}.{key}"


# ── Shared SQL fragments ───────────────────────────────────────────────────

def _ref(model: str) -> str:
    """``{{ ref('model') }}`` — the dbt reference every MESA model uses."""
    return "{{ ref('" + model + "') }}"


def _indent(text: str, spaces: int) -> str:
    pad = " " * spaces
    return "\n".join(pad + line if line.strip() else line
                     for line in text.splitlines())


def _cte(name: str, body: str) -> str:
    return f"{name} AS (\n{_indent(body, 2)}\n)"


def _check_ident(value: str, what: str) -> None:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"cross_entity: {what} must be a non-empty string.")


# ── P1 / P2: child aggregate ───────────────────────────────────────────────

def _cte_name_for(related_alias: str, anchor_alias: str,
                  related_entity: str | None, anchor_entity: str | None) -> str:
    """The keyed CTE's name, derived from the ENTITY names when known.

    An alias can be mangled for a reserved word (``Order`` -> ``OrderTbl``),
    and a CTE name that changes under the author is a reference that breaks:
    the author writes ``OrderByCustomer.Total`` in a ``value_expr`` and the
    composer emits ``OrderTblByCustomer``.
    """
    return f"{related_entity or related_alias}By{anchor_entity or anchor_alias}"


def compose_child_aggregate_metric(
    *,
    anchor_model: str,
    related_model: str,
    anchor_alias: str,
    related_alias: str,
    anchor_key: str,
    related_key: str,
    metric_name: str,
    agg_expr: str,
    where: str | None = None,
    coalesce_default: str | None = None,
    dialect: str,
    key_type: str | None = None,
    cte_name: str | None = None,
    anchor_entity: str | None = None,
    related_entity: str | None = None,
) -> str:
    """P1/P2 — aggregate the related entity in a CTE, join it on a system key.

    This is the shape that replaces a terminal join. The related entity is read
    **only** inside the CTE, aggregated to the anchor's grain, and joined on a
    key both entities carry. The anchor's raw is the only thing in the terminal
    ``FROM``.

    Args:
        anchor_model: The anchor's raw model, e.g. ``"raw_customer"``.
        related_model: The related entity's raw model, e.g. ``"raw_order"``.
        anchor_alias: Alias for the anchor in the terminal select.
        related_alias: Alias for the related entity inside the CTE.
        anchor_key: The key name on the anchor's ``SystemIds``.
        related_key: The key name on the related entity's ``SystemIds``.
        metric_name: The output column name. The metric's two output columns
            are ``<anchor_alias>.ID`` and this.
        agg_expr: The aggregate, written against ``related_alias``. Kept
            verbatim — this function does not "improve" it.
        where: An optional filter. It goes **inside the CTE**, never in the
            terminal ``ON`` — a filter in the ``ON`` is METRIC-001.
        coalesce_default: When given, the terminal projection is
            ``COALESCE(<cte>.<metric>, <default>)``. ``None`` adds no COALESCE,
            which is the correct default: the original metric returned a row
            only for anchors that had children, and the combiner zero-fills
            where it is meant to. Adding a COALESCE the original didn't have
            changes the metric table's contents.
        dialect: A MESA warehouse name or accepted alias.
        key_type: The cast type for a Snowflake key read. Required there.
        cte_name: Override the generated CTE name.

    Returns:
        The metric SQL, ready to write to a metric file.

    Raises:
        ValueError: on a missing identifier, an unknown dialect, or a Snowflake
            read with no ``key_type``.
    """
    for value, what in (
        (anchor_model, "anchor_model"),
        (related_model, "related_model"),
        (anchor_alias, "anchor_alias"),
        (related_alias, "related_alias"),
        (anchor_key, "anchor_key"),
        (related_key, "related_key"),
        (metric_name, "metric_name"),
        (agg_expr, "agg_expr"),
    ):
        _check_ident(value, what)

    if anchor_model == related_model:
        raise ValueError(
            "cross_entity: anchor_model and related_model are the same model. "
            "A cross-entity metric reads a DIFFERENT entity — if the metric "
            "only reads its own raw, it needs no CTE."
        )

    read = system_key_read(dialect, related_alias, related_key, key_type)
    cte = cte_name or _cte_name_for(
        related_alias, anchor_alias, related_entity, anchor_entity)

    cte_lines = [
        f"SELECT",
        f"  {read} AS {related_key}",
        f"  , {agg_expr} AS {metric_name}",
        f"FROM {_ref(related_model)} AS {related_alias}",
    ]
    if where:
        cte_lines.append(f"WHERE {where}")
    cte_lines.append("GROUP BY 1")

    anchor_read = system_key_read(dialect, anchor_alias, anchor_key, key_type)
    value = f"{cte}.{metric_name}"
    if coalesce_default is not None:
        value = f"COALESCE({value}, {coalesce_default})"

    terminal = [
        "SELECT",
        f"  {anchor_alias}.ID AS ID",
        f"  , {value} AS {metric_name}",
        f"FROM {_ref(anchor_model)} AS {anchor_alias}",
        f"LEFT JOIN {cte}",
        f"  ON {cte}.{related_key} = {anchor_read}",
    ]

    return "WITH " + _cte(cte, "\n".join(cte_lines)) + "\n" + "\n".join(terminal)


# ── The filtered-flag shape ────────────────────────────────────────────────

def compose_filtered_flag_metric(
    *,
    anchor_model: str,
    related_model: str,
    anchor_alias: str,
    related_alias: str,
    anchor_key: str,
    related_key: str,
    metric_name: str,
    predicate: str,
    dialect: str,
    key_type: str | None = None,
    cte_name: str | None = None,
    anchor_entity: str | None = None,
    related_entity: str | None = None,
) -> str:
    """The filtered-flag shape — a 0/1 flag from whether a related row exists.

    The filter lives **inside** the CTE. A filter in the terminal ``ON``
    (``… AND Customer.MarketSegment = 'BUILDING'``) is METRIC-001, and it is
    also wrong: it silently turns the LEFT JOIN into a filter on the anchor.

    Args:
        predicate: The filter, written against ``related_alias``. Goes inside
            the CTE.
        (other args as :func:`compose_child_aggregate_metric`)

    Returns:
        The metric SQL. The output is ``<anchor_alias>.ID`` and a 0/1 flag.
    """
    for value, what in (
        (anchor_model, "anchor_model"),
        (related_model, "related_model"),
        (anchor_alias, "anchor_alias"),
        (related_alias, "related_alias"),
        (anchor_key, "anchor_key"),
        (related_key, "related_key"),
        (metric_name, "metric_name"),
        (predicate, "predicate"),
    ):
        _check_ident(value, what)

    if anchor_model == related_model:
        raise ValueError(
            "cross_entity: anchor_model and related_model are the same model."
        )

    read = system_key_read(dialect, related_alias, related_key, key_type)
    cte = cte_name or _cte_name_for(
        related_alias, anchor_alias, related_entity, anchor_entity)

    cte_lines = [
        "SELECT",
        f"  {read} AS {related_key}",
        f"FROM {_ref(related_model)} AS {related_alias}",
        f"WHERE {predicate}",
        "GROUP BY 1",
    ]

    anchor_read = system_key_read(dialect, anchor_alias, anchor_key, key_type)

    terminal = [
        "SELECT",
        f"  {anchor_alias}.ID AS ID",
        f"  , CASE WHEN {cte}.{related_key} IS NOT NULL THEN 1 ELSE 0 END "
        f"AS {metric_name}",
        f"FROM {_ref(anchor_model)} AS {anchor_alias}",
        f"LEFT JOIN {cte}",
        f"  ON {cte}.{related_key} = {anchor_read}",
    ]

    return "WITH " + _cte(cte, "\n".join(cte_lines)) + "\n" + "\n".join(terminal)


# ── P4: global scalar ──────────────────────────────────────────────────────

def compose_global_scalar_metric(
    *,
    anchor_model: str,
    related_model: str,
    anchor_alias: str,
    related_alias: str,
    anchor_key: str,
    related_key: str,
    metric_name: str,
    scalar_expr: str,
    value_expr: str,
    dialect: str,
    key_type: str | None = None,
    cte_name: str | None = None,
    scalar_cte_name: str = "AsOfValue",
    anchor_entity: str | None = None,
    related_entity: str | None = None,
) -> str:
    """P4 — a per-anchor CTE plus a global scalar CTE, combined with a CROSS JOIN.

    The case this exists for: "days since this customer's last order, measured
    against the latest order date in the whole dataset". The second half has no
    key to join on — it is one value for every row — so it is a scalar CTE and
    a CROSS JOIN, not a join on a key that doesn't exist.

    METRIC-005 reports the scalar CTE at ``info``. That is deliberate: the rule
    says "join on a system key", and here there isn't one, so the shape is
    legitimate and worth naming rather than flagging.

    The scalar CTE is named ``AsOfValue``, not ``AsOf``. ``ASOF`` is a DuckDB
    keyword (the ASOF JOIN), so ``WITH AsOf AS (...)`` is a Parser Error there —
    and DuckDB is the engine the zoo gate runs on. SPEC_117's appendix spells it
    ``AsOf``; that spelling does not run.

    Args:
        scalar_expr: The global aggregate, e.g. ``"MAX(OrderDate)"``.
        value_expr: The terminal expression, written against the two CTE
            aliases, e.g.
            ``"datediff('day', LastOrderByCustomer.LastOrderDate, AsOf.AsOfDate)"``.
        (other args as :func:`compose_child_aggregate_metric`)

    Returns:
        The metric SQL: two CTEs, a LEFT JOIN on the key, a CROSS JOIN on the
        scalar.
    """
    for value, what in (
        (anchor_model, "anchor_model"),
        (related_model, "related_model"),
        (anchor_alias, "anchor_alias"),
        (related_alias, "related_alias"),
        (anchor_key, "anchor_key"),
        (related_key, "related_key"),
        (metric_name, "metric_name"),
        (scalar_expr, "scalar_expr"),
        (value_expr, "value_expr"),
        (scalar_cte_name, "scalar_cte_name"),
    ):
        _check_ident(value, what)

    if anchor_model == related_model:
        raise ValueError(
            "cross_entity: anchor_model and related_model are the same model."
        )
    if scalar_cte_name == (cte_name or _cte_name_for(
            related_alias, anchor_alias, related_entity, anchor_entity)):
        raise ValueError(
            "cross_entity: the scalar CTE and the keyed CTE have the same name."
        )
    if scalar_cte_name.lower() in _RESERVED_CTE_NAMES:
        raise ValueError(
            f"cross_entity: '{scalar_cte_name}' is a reserved word and cannot "
            f"name a CTE. ASOF is a DuckDB keyword, so `WITH AsOf AS (...)` is "
            f"a Parser Error there. Use a name like 'AsOfValue'."
        )

    read = system_key_read(dialect, related_alias, related_key, key_type)
    cte = cte_name or _cte_name_for(
        related_alias, anchor_alias, related_entity, anchor_entity)

    keyed_lines = [
        "SELECT",
        f"  {read} AS {related_key}",
        f"  , {scalar_expr} AS {metric_name}",
        f"FROM {_ref(related_model)} AS {related_alias}",
        "GROUP BY 1",
    ]
    scalar_lines = [
        "SELECT",
        f"  {scalar_expr} AS {metric_name}",
        f"FROM {_ref(related_model)} AS {related_alias}",
    ]

    anchor_read = system_key_read(dialect, anchor_alias, anchor_key, key_type)

    terminal = [
        "SELECT",
        f"  {anchor_alias}.ID AS ID",
        f"  , {value_expr} AS {metric_name}",
        f"FROM {_ref(anchor_model)} AS {anchor_alias}",
        f"LEFT JOIN {cte}",
        f"  ON {cte}.{related_key} = {anchor_read}",
        f"CROSS JOIN {scalar_cte_name}",
    ]

    return (
        "WITH "
        + _cte(cte, "\n".join(keyed_lines))
        + "\n, "
        + _cte(scalar_cte_name, "\n".join(scalar_lines))
        + "\n"
        + "\n".join(terminal)
    )
