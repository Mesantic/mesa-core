# ------------------------------------------------------------------------
# mesa-core (c) 2026 Mesantic LLC. MIT License (see LICENSE).
# MESA(tm) and Mesantic(tm) are trademarks of Mesantic LLC.
# ------------------------------------------------------------------------
"""system_keys.py — read the system keys a raw carries.

SPEC_117 S1A. A raw declares the other entities' keys it carries inside a
``SystemIds`` container. The container looks different on every warehouse, so
this module has one recognizer per form and returns the key names either way.

The four forms, all VERIFIED against real files:

    DuckDB      {'OrderKey': Orders.o_orderkey, 'CustomerKey': Orders.o_custkey}
    BigQuery    STRUCT(Orders.o_orderkey AS OrderKey, Orders.o_custkey AS CustomerKey)
    Snowflake   OBJECT_CONSTRUCT_KEEP_NULL('OrderKey', Orders.o_orderkey, ...)
    flat        Orders.o_custkey AS SystemIds_CustomerKey

The trap this module exists to avoid: a lazy regex stops at the first ``AS``,
and ``CAST(x AS STRING)`` inside a struct body is a perfectly ordinary thing to
write. Every scan here balances parentheses instead. That bug already cost a
test cycle once, on ``_find_foreign_hashes``.
"""
from __future__ import annotations

import re

__all__ = [
    "parse_system_keys",
    "SYSTEM_IDS_ALIASES",
    "FLAT_PREFIX",
]

# The container names mesa-core recognises. D-1 says the product uses
# `SystemIds` everywhere and does not add a `SourceKeys` alias — but existing
# projects have the older names, and a check that can't see them would report
# every one of their raws as carrying no keys at all.
SYSTEM_IDS_ALIASES = (
    "SystemIds",
    "SystemId",
    "SystemIdentifiers",
    "SourceSystemIds",
)

# Flat targets (Redshift, T-SQL) carry the key as `SystemIds_<Key>`.
FLAT_PREFIX = "SystemIds_"

_STRING = re.compile(r"'([^']*)'|\"([^\"]*)\"")


def _skip_string(sql: str, i: int) -> int:
    """If sql[i] opens a quoted string, return the index just past it."""
    q = sql[i]
    i += 1
    while i < len(sql):
        if sql[i] == q:
            if i + 1 < len(sql) and sql[i + 1] == q:  # doubled quote
                i += 2
                continue
            return i + 1
        i += 1
    return i


def _match_paren(sql: str, open_idx: int) -> int:
    """Index of the ``)`` that closes the ``(`` at ``open_idx``, or -1.

    Balances parentheses and skips quoted strings, so a ``CAST(x AS STRING)``
    or a ``'('`` inside a literal can't end the scan early.
    """
    depth = 0
    i = open_idx
    n = len(sql)
    while i < n:
        c = sql[i]
        if c in ("'", '"'):
            i = _skip_string(sql, i)
            continue
        if c == "(":
            depth += 1
        elif c == ")":
            depth -= 1
            if depth == 0:
                return i
        i += 1
    return -1


def _find_container(sql: str, alias: str) -> tuple[int, int] | None:
    """Locate ``<container> AS <alias>`` and return (body_start, body_end).

    Returns the span *inside* the container's parentheses, or None when the
    alias isn't present. Handles both ``{...} AS SystemIds`` (DuckDB struct
    literal) and ``FUNC(...) AS SystemIds`` (BigQuery / Snowflake).
    """
    pattern = re.compile(r"\bAS\s+" + re.escape(alias) + r"\b", re.IGNORECASE)
    for m in pattern.finditer(sql):
        # Walk backwards over whitespace to whatever precedes the AS.
        j = m.start() - 1
        while j >= 0 and sql[j] in " \t\r\n":
            j -= 1
        if j < 0:
            continue
        if sql[j] == ")":
            # FUNC(...) AS Alias — find the matching open paren.
            depth = 0
            k = j
            while k >= 0:
                if sql[k] == ")":
                    depth += 1
                elif sql[k] == "(":
                    depth -= 1
                    if depth == 0:
                        return (k + 1, j)
                k -= 1
            continue
        if sql[j] == "}":
            # {...} AS Alias — DuckDB struct literal.
            depth = 0
            k = j
            while k >= 0:
                if sql[k] == "}":
                    depth += 1
                elif sql[k] == "{":
                    depth -= 1
                    if depth == 0:
                        return (k + 1, j)
                k -= 1
            continue
    return None


def _keys_from_duckdb_body(body: str) -> list[str]:
    """``'OrderKey': expr, 'CustomerKey': expr`` -> ['OrderKey', 'CustomerKey']."""
    keys: list[str] = []
    for m in re.finditer(r"['\"]([A-Za-z_][A-Za-z0-9_]*)['\"]\s*:", body):
        keys.append(m.group(1))
    return keys


def _keys_from_bigquery_body(body: str) -> list[str]:
    """``expr AS OrderKey, expr AS CustomerKey`` -> ['OrderKey', 'CustomerKey'].

    Splits on top-level commas first, so an ``AS`` inside a nested CAST can't
    be mistaken for the member alias.
    """
    keys: list[str] = []
    for item in _split_top_level(body):
        m = re.search(r"\bAS\s+([A-Za-z_][A-Za-z0-9_]*)\s*$", item.strip(), re.IGNORECASE)
        if m:
            keys.append(m.group(1))
    return keys


def _keys_from_snowflake_body(body: str) -> list[str]:
    """``'OrderKey', expr, 'CustomerKey', expr`` -> ['OrderKey', 'CustomerKey'].

    The key names are the string literals at even positions. Reading them by
    position rather than by pattern is what makes this robust against an
    expression that happens to contain a quoted string.
    """
    items = [i.strip() for i in _split_top_level(body)]
    keys: list[str] = []
    for i in range(0, len(items) - 1, 2):
        m = _STRING.fullmatch(items[i])
        if m:
            keys.append(m.group(1) if m.group(1) is not None else m.group(2))
    return keys


def _split_top_level(text: str) -> list[str]:
    """Split on commas at paren depth 0, outside strings."""
    parts: list[str] = []
    depth = 0
    start = 0
    i = 0
    n = len(text)
    while i < n:
        c = text[i]
        if c in ("'", '"'):
            i = _skip_string(text, i)
            continue
        if c == "(":
            depth += 1
        elif c == ")":
            depth -= 1
        elif c == "," and depth == 0:
            parts.append(text[start:i])
            start = i + 1
        i += 1
    parts.append(text[start:])
    return parts


def parse_system_keys(sql: str) -> tuple[str, ...]:
    """Every system key the raw carries, in declaration order, deduped.

    Recognises all four container forms. Returns an empty tuple when the raw
    carries no keys — which is a legitimate state for an entity that references
    nothing, not an error.

    A key declared twice (once in the struct, once flat) appears once. That
    duplication is STRUCT-009's finding, not this function's.
    """
    if not sql:
        return ()

    keys: list[str] = []

    for alias in SYSTEM_IDS_ALIASES:
        span = _find_container(sql, alias)
        if span is None:
            continue
        body = sql[span[0]:span[1]]
        # Which form is it? The body tells us: a `'Key':` pair is DuckDB, a
        # leading string literal followed by a comma is Snowflake, and a
        # trailing `AS Key` is BigQuery.
        if re.search(r"['\"][A-Za-z_][A-Za-z0-9_]*['\"]\s*:", body):
            found = _keys_from_duckdb_body(body)
        elif re.match(r"\s*['\"]", body):
            found = _keys_from_snowflake_body(body)
        else:
            found = _keys_from_bigquery_body(body)
        for k in found:
            if k not in keys:
                keys.append(k)

    # Flat form: `expr AS SystemIds_<Key>`.
    for m in re.finditer(
            r"\bAS\s+" + re.escape(FLAT_PREFIX) + r"([A-Za-z_][A-Za-z0-9_]*)",
            sql, re.IGNORECASE):
        k = m.group(1)
        if k not in keys:
            keys.append(k)

    return tuple(keys)
