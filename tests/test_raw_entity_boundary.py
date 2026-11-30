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
    """Golden positive: a raw model joins another entity's raw by warehouse path.

    SPEC_120: a bare warehouse path is decided by the caller's registry, not by
    the name. The SQL is unchanged — the caller now supplies the project that
    says ``proj.semantic.CustomerRaw`` is the Customer entity, which is the
    lineage fact the finding was always meant to rest on.
    """
    sql = (
        "SELECT\n"
        "  TO_BASE64(SHA256(CAST(E.event_id AS STRING))) AS ID\n"
        "  , C.customer_name AS CustomerName\n"
        "FROM {{ source('src', 'events') }} AS E\n"
        "LEFT JOIN `proj.semantic.CustomerRaw` AS C\n"
        "  ON E.customer_id = C.SystemIds.CustomerId\n"
    )
    result = verify_raw_contract(
        sql,
        entity_name="OrderEvent",
        entity_registry={"CustomerRaw": "Customer"},
    )
    assert CODE_CROSS_ENTITY_JOIN in {f.code for f in result.findings}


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


# ── SPEC_120: a bare table path is decided by the registry, not the name ────
#
# A source table called `raw_customers` is a source table. Nothing in the SQL
# says it's a mesa model, so a name prefix can't decide that it is. A bare path
# counts as another entity's raw only when the caller's project says so. A
# `ref()` keeps the name-based reading, because a ref() names a model in the
# project by definition.

def test_bare_source_table_named_raw_is_not_a_finding():
    """`FROM source.raw_customers` with no registry is a source read, not a join."""
    sql = (
        "SELECT\n"
        "  TO_BASE64(SHA256(CAST(source_id AS STRING))) AS ID\n"
        "  , source_id\n"
        "FROM source.raw_customers\n"
    )
    assert CODE_CROSS_ENTITY_JOIN not in _codes(sql, entity_name="Customer")


def test_bare_backticked_path_named_raw_is_not_a_finding():
    """``FROM `project.dataset.raw_x` `` with no registry is a source read."""
    sql = (
        "SELECT\n"
        "  TO_BASE64(SHA256(CAST(x.Id AS STRING))) AS ID\n"
        "  , x.flag AS Flag\n"
        "FROM `project.dataset.raw_x` AS x\n"
    )
    assert CODE_CROSS_ENTITY_JOIN not in _codes(sql, entity_name="Order")


def test_bare_table_named_raw_is_not_a_finding_without_a_registry():
    """`FROM raw_order` with no registry: the caller can't say it's a mesa model."""
    sql = (
        "SELECT\n"
        "  TO_BASE64(SHA256(CAST(O.order_id AS STRING))) AS ID\n"
        "FROM raw_order AS O\n"
    )
    assert CODE_CROSS_ENTITY_JOIN not in _codes(sql, entity_name="Customer")


def test_bare_table_in_the_registry_is_a_finding():
    """The registry says `raw_order` is the Order entity, so this is a finding."""
    sql = (
        "SELECT\n"
        "  TO_BASE64(SHA256(CAST(C.customer_id AS STRING))) AS ID\n"
        "  , O.order_total AS OrderTotal\n"
        "FROM raw_customer AS C\n"
        "LEFT JOIN raw_order AS O ON O.customer_id = C.customer_id\n"
    )
    result = verify_raw_contract(
        sql,
        entity_name="Customer",
        entity_registry={"raw_order": "Order"},
    )
    hits = [f for f in result.findings if f.code == CODE_CROSS_ENTITY_JOIN]
    assert hits, "a registered other-entity raw must be reported"
    assert "raw_order" in hits[0].message


def test_bare_table_in_the_registry_as_own_entity_is_not_a_finding():
    """The registry says `raw_order` is the Order entity and this model IS Order."""
    sql = (
        "SELECT\n"
        "  TO_BASE64(SHA256(CAST(O.order_id AS STRING))) AS ID\n"
        "  , P.prior_total AS PriorTotal\n"
        "FROM raw_order AS O\n"
        "LEFT JOIN raw_order AS P ON P.order_id = O.prior_order_id\n"
    )
    result = verify_raw_contract(
        sql,
        entity_name="Order",
        entity_registry={"raw_order": "Order"},
    )
    assert CODE_CROSS_ENTITY_JOIN not in {f.code for f in result.findings}


def test_ref_without_a_registry_still_reads_the_name():
    """A ref() names a model in the project, so the naming convention is fair."""
    sql = (
        "SELECT\n"
        "  TO_BASE64(SHA256(CAST(C.customer_id AS STRING))) AS ID\n"
        "  , O.order_total AS OrderTotal\n"
        "FROM {{ ref('CustomerRaw') }} AS C\n"
        "LEFT JOIN {{ ref('OrderRaw') }} AS O ON O.customer_id = C.customer_id\n"
    )
    assert CODE_CROSS_ENTITY_JOIN in _codes(sql, entity_name="Customer")


def test_ref_to_own_entity_is_not_a_finding():
    """A ref() to this model's own raw is a self-reference, not a finding."""
    sql = (
        "SELECT\n"
        "  TO_BASE64(SHA256(CAST(O.order_id AS STRING))) AS ID\n"
        "  , P.prior_total AS PriorTotal\n"
        "FROM {{ ref('OrderRaw') }} AS O\n"
        "LEFT JOIN {{ ref('OrderRaw') }} AS P ON P.order_id = O.prior_order_id\n"
    )
    assert CODE_CROSS_ENTITY_JOIN not in _codes(sql, entity_name="Order")


def test_bare_join_resolved_by_the_registry_is_a_finding():
    """`JOIN raw_policy` where the registry says Policy, from an Order model."""
    sql = (
        "SELECT\n"
        "  TO_BASE64(SHA256(CAST(O.order_id AS STRING))) AS ID\n"
        "  , P.policy_number AS PolicyNumber\n"
        "FROM raw_order AS O\n"
        "LEFT JOIN raw_policy AS P ON P.policy_id = O.policy_id\n"
    )
    result = verify_raw_contract(
        sql,
        entity_name="Order",
        entity_registry={"raw_policy": "Policy"},
    )
    hits = [f for f in result.findings if f.code == CODE_CROSS_ENTITY_JOIN]
    assert hits, "a registered other-entity raw must be reported"
    assert "raw_policy" in hits[0].message


def test_bare_table_without_a_raw_prefix_is_unchanged():
    """`FROM customers` was never a finding and still isn't."""
    sql = (
        "SELECT\n"
        "  TO_BASE64(SHA256(CAST(C.customer_id AS STRING))) AS ID\n"
        "FROM customers AS C\n"
    )
    assert CODE_CROSS_ENTITY_JOIN not in _codes(sql, entity_name="Customer")


# ── SPEC_120: the two governance SQL strings, verbatim ─────────────────────
#
# These are the exact strings from the two governance tests that were failing.
# They're copied here so mesa-core proves the fix on its own, without needing
# the governance suite to run.

_GOVERNANCE_P31_SQL = """
        SELECT
            TO_BASE64(SHA256(CONCAT(source_id, source_type))) AS ID,
            source_id,
            source_type,
            customer_name,
            customer_email,
            CURRENT_TIMESTAMP() AS _loaded_at
        FROM source.raw_customers
        """

_GOVERNANCE_TRANSFORM_ONLY_SQL = """\
SELECT
    TO_BASE64(SHA256(CAST(x.Id AS STRING))) AS ID,
    IF(x.flag = true, 1, 0) AS FlagInt,
    SAFE_CAST(x.ts AS TIMESTAMP) AS EventTs,
    CASE WHEN x.status = 'active' THEN 'A' ELSE 'I' END AS StatusCode,
    COALESCE(x.region, 'UNKNOWN') AS Region,
    ROW_NUMBER() OVER (PARTITION BY x.Id ORDER BY x.updated_at DESC) AS rn
FROM `project.dataset.raw_x` AS x
"""


def test_governance_p31_sql_is_verified():
    """`FROM source.raw_customers` must come back verified, not contradicted."""
    vr = verify_raw_contract(_GOVERNANCE_P31_SQL, "ID")
    assert vr.status == "verified", [f.code for f in vr.findings]
    assert not vr.blocking_findings()


def test_governance_transform_only_sql_is_not_blocked():
    """``FROM `project.dataset.raw_x` `` must not produce a blocking finding."""
    vr = verify_raw_contract(_GOVERNANCE_TRANSFORM_ONLY_SQL, "ID")
    assert not vr.blocking_findings(), [f.code for f in vr.findings]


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
