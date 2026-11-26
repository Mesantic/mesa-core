# ------------------------------------------------------------------------
# mesa-core (c) 2026 Mesantic LLC. MIT License (see LICENSE).
# MESA(tm) and Mesantic(tm) are trademarks of Mesantic LLC.
# ------------------------------------------------------------------------
"""SPEC_114 STRUCT-005 / STRUCT-008 — the raw-layer entity boundary.

The rule: a raw model never resolves another entity at build time, and the only
hash in a raw model is its own ID. It carries the other entity's SYSTEM KEY
as-is and the join happens at the point of need (a metric's CTE, or a view).

These tests are the golden positive / golden negative / name-collision set the
spec's definition of done requires. Every fixture is synthetic — mesa-core is
MIT and public, so no real domain, table, or column name appears here.
"""

from __future__ import annotations

import pytest

from mesa_core.validate.mesa_verifier import (
    CODE_CROSS_ENTITY_JOIN,
    CODE_FOREIGN_HASH,
    verify_raw_contract,
)


def _codes(sql: str, entity_name: str | None = None) -> set[str]:
    return {
        f.code
        for f in verify_raw_contract(sql, entity_name=entity_name).findings
    }


# ── STRUCT-005: a raw model resolves another entity ─────────────────────────

def test_cross_entity_ref_fires():
    """Golden positive: a raw model ref()s another entity's raw."""
    sql = (
        "SELECT\n"
        "  TO_BASE64(SHA256(CAST(E.event_id AS STRING))) AS ID\n"
        "  , C.customer_name AS CustomerName\n"
        "FROM {{ source('src', 'events') }} AS E\n"
        "LEFT JOIN {{ ref('CustomerRaw') }} AS C\n"
        "  ON E.customer_id = C.SystemIds.CustomerId\n"
    )
    assert CODE_CROSS_ENTITY_JOIN in _codes(sql, entity_name="OrderEvent")


def test_cross_entity_join_fires():
    """Golden positive: a raw model joins another entity's raw by warehouse path."""
    sql = (
        "SELECT\n"
        "  TO_BASE64(SHA256(CAST(E.event_id AS STRING))) AS ID\n"
        "  , C.customer_name AS CustomerName\n"
        "FROM {{ source('src', 'events') }} AS E\n"
        "LEFT JOIN `proj.semantic.CustomerRaw` AS C\n"
        "  ON E.customer_id = C.SystemIds.CustomerId\n"
    )
    assert CODE_CROSS_ENTITY_JOIN in _codes(sql, entity_name="OrderEvent")


def test_carrying_the_system_key_passes():
    """Golden negative: the same relationship carried as a key, no join."""
    sql = (
        "SELECT\n"
        "  TO_BASE64(SHA256(CAST(E.event_id AS STRING))) AS ID\n"
        "  , STRUCT(\n"
        "      E.customer_id AS CustomerId\n"
        "      , E.source_system AS SourceSystem\n"
        "    ) AS SystemIds\n"
        "FROM {{ source('src', 'events') }} AS E\n"
    )
    assert CODE_CROSS_ENTITY_JOIN not in _codes(sql, entity_name="OrderEvent")


def test_own_source_joins_are_unlimited():
    """Golden negative: joining many of the raw model's OWN sources is fine."""
    sql = (
        "SELECT\n"
        "  TO_BASE64(SHA256(CAST(E.event_id AS STRING))) AS ID\n"
        "  , A.attr_one AS AttrOne\n"
        "  , B.attr_two AS AttrTwo\n"
        "  , D.attr_three AS AttrThree\n"
        "FROM {{ source('src', 'events') }} AS E\n"
        "LEFT JOIN {{ source('src', 'attr_a') }} AS A ON A.event_id = E.event_id\n"
        "LEFT JOIN {{ source('src', 'attr_b') }} AS B ON B.event_id = E.event_id\n"
        "LEFT JOIN {{ source('src', 'attr_c') }} AS D ON D.event_id = E.event_id\n"
    )
    assert CODE_CROSS_ENTITY_JOIN not in _codes(sql, entity_name="OrderEvent")


def test_self_reference_is_not_a_finding():
    """A raw model reading its own raw (self-join) is not resolving ANOTHER entity."""
    sql = (
        "SELECT\n"
        "  TO_BASE64(SHA256(CAST(E.event_id AS STRING))) AS ID\n"
        "  , P.prior_value AS PriorValue\n"
        "FROM {{ source('src', 'events') }} AS E\n"
        "LEFT JOIN {{ ref('OrderEventRaw') }} AS P\n"
        "  ON P.event_id = E.prior_event_id\n"
    )
    assert CODE_CROSS_ENTITY_JOIN not in _codes(sql, entity_name="OrderEvent")


def test_unknown_entity_name_reports_conservatively():
    """When the entity name isn't known, every other-entity ref is reported."""
    sql = (
        "SELECT\n"
        "  TO_BASE64(SHA256(CAST(E.event_id AS STRING))) AS ID\n"
        "FROM {{ source('src', 'events') }} AS E\n"
        "LEFT JOIN {{ ref('CustomerRaw') }} AS C ON E.customer_id = C.ID\n"
    )
    assert CODE_CROSS_ENTITY_JOIN in _codes(sql, entity_name=None)


def test_snake_case_raw_naming_is_detected():
    """Name-collision guard: `raw_<entity>` naming must be caught too.

    STRUCT-003 keys on the `<Entity>Raw` suffix and is blind to this convention.
    The boundary check must not inherit that blind spot.
    """
    sql = (
        "SELECT\n"
        "  TO_BASE64(SHA256(CAST(E.event_id AS STRING))) AS ID\n"
        "FROM {{ source('src', 'events') }} AS E\n"
        "LEFT JOIN {{ ref('raw_customer') }} AS C ON E.customer_id = C.ID\n"
    )
    assert CODE_CROSS_ENTITY_JOIN in _codes(sql, entity_name="OrderEvent")


def test_non_conventional_raw_name_detected_with_registry():
    """A loaded-project registry must resolve non-conventional raw model names."""
    sql = (
        "SELECT\n"
        "  TO_BASE64(SHA256(CAST(E.event_id AS STRING))) AS ID\n"
        "FROM {{ source('src', 'events') }} AS E\n"
        "LEFT JOIN {{ ref('customer_semantic_raw') }} AS C ON E.customer_id = C.ID\n"
    )
    result = verify_raw_contract(
        sql,
        entity_name="OrderEvent",
        entity_registry={"customer_semantic_raw": "Customer"},
    )
    assert CODE_CROSS_ENTITY_JOIN in {f.code for f in result.findings}


def test_non_conventional_self_name_skips_with_registry():
    """Registry lookup must still skip self-references once resolved."""
    sql = (
        "SELECT\n"
        "  TO_BASE64(SHA256(CAST(E.event_id AS STRING))) AS ID\n"
        "FROM {{ source('src', 'events') }} AS E\n"
        "LEFT JOIN {{ ref('orderevent_semantic_raw') }} AS P ON E.event_id = P.ID\n"
    )
    result = verify_raw_contract(
        sql,
        entity_name="OrderEvent",
        entity_registry={"orderevent_semantic_raw": "OrderEvent"},
    )
    assert CODE_CROSS_ENTITY_JOIN not in {f.code for f in result.findings}


# ── STRUCT-008: a raw model hashes something that isn't its own ID ──────────

def test_hashed_link_fires():
    """Golden positive: a link built by hashing another entity's key."""
    sql = (
        "SELECT\n"
        "  TO_BASE64(SHA256(CAST(E.event_id AS STRING))) AS ID\n"
        "  , STRUCT(\n"
        "      TO_BASE64(SHA256(E.customer_id)) AS CustomerId\n"
        "    ) AS Customer\n"
        "FROM {{ source('src', 'events') }} AS E\n"
    )
    assert CODE_FOREIGN_HASH in _codes(sql, entity_name="OrderEvent")


def test_carried_key_passes():
    """Golden negative: the same relationship carried as-is, unhashed."""
    sql = (
        "SELECT\n"
        "  TO_BASE64(SHA256(CAST(E.event_id AS STRING))) AS ID\n"
        "  , STRUCT(\n"
        "      E.customer_id AS CustomerId\n"
        "    ) AS SystemIds\n"
        "FROM {{ source('src', 'events') }} AS E\n"
    )
    assert CODE_FOREIGN_HASH not in _codes(sql, entity_name="OrderEvent")


def test_cast_as_string_is_not_a_phantom_alias():
    """Regression: `CAST(x AS STRING)` inside the hash must not read as an alias.

    A lazy `.*?AS` regex stops at `AS STRING` and reports a phantom foreign
    hash. The alias is resolved by paren-balancing instead.
    """
    sql = (
        "SELECT\n"
        "  TO_BASE64(SHA256(CAST(Customer.c_custkey AS STRING))) AS ID\n"
        "  , Customer.c_name AS CustomerName\n"
        "FROM {{ source('tpch', 'customer') }} AS Customer\n"
    )
    assert CODE_FOREIGN_HASH not in _codes(sql, entity_name="Customer")


def test_only_the_identity_hash_passes():
    """Golden negative: a raw model whose only hash is its own ID."""
    sql = (
        "SELECT\n"
        "  BASE64_ENCODE(SHA2_BINARY(TO_VARCHAR(E.event_id), 256)) AS ID\n"
        "  , E.amount AS Amount\n"
        "FROM {{ source('src', 'events') }} AS E\n"
    )
    assert CODE_FOREIGN_HASH not in _codes(sql, entity_name="OrderEvent")


# ── Both findings are blocking ──────────────────────────────────────────────

@pytest.mark.parametrize("sql,code", [
    (
        "SELECT TO_BASE64(SHA256(CAST(E.id AS STRING))) AS ID\n"
        "FROM {{ source('s', 'e') }} AS E\n"
        "LEFT JOIN {{ ref('CustomerRaw') }} AS C ON E.cid = C.ID\n",
        CODE_CROSS_ENTITY_JOIN,
    ),
    (
        "SELECT TO_BASE64(SHA256(CAST(E.id AS STRING))) AS ID\n"
        "  , TO_BASE64(SHA256(E.cid)) AS CustomerId\n"
        "FROM {{ source('s', 'e') }} AS E\n",
        CODE_FOREIGN_HASH,
    ),
])
def test_boundary_findings_block(sql: str, code: str):
    """Both boundary findings are `block`, so `mesa validate` exits non-zero."""
    result = verify_raw_contract(sql, entity_name="OrderEvent")
    blocking = {f.code for f in result.blocking_findings()}
    assert code in blocking
    assert result.status == "contradicted"
