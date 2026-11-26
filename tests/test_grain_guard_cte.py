# ------------------------------------------------------------------------
# mesa-core (c) 2026 Mesantic LLC. MIT License (see LICENSE).
# ------------------------------------------------------------------------
"""SPEC_117 S1D — the grain guard follows the CTE.

The bug this file pins, in the spec's words:

    a V2 metric whose terminal `LEFT JOIN` target is a CTE that reads a
    one-to-many related entity with no `GROUP BY` in the CTE must produce
    `CODE_FANOUT_BLOCKED`. Today it returns `[]`.

Why it matters: V2 moves the related entity out of the terminal FROM and into
a CTE. The old guard looked for the risky table in the terminal JOIN targets,
so a V2 metric that reads a one-to-many entity through an uncollapsed CTE
looked clean — and it fans out exactly as badly as the V1 shape did.

The second half of the bug is the whole-file shortcut: one aggregate anywhere
in the SQL marked EVERY join collapsed. So a metric with a collapsed CTE and an
uncollapsed one passed, because the first CTE's `SUM` vouched for the second.

The rule the fix implements, per CTE rather than per file:

  * find the relations in each CTE's own FROM **and** JOINs;
  * decide "collapsed" from that CTE's own body — its own cross-row aggregate
    or dedup marker keyed on the join key;
  * a CTE that reads a one-to-many entity with no collapse, joined to the
    anchor in the terminal select, is a fan-out.

The existing whole-SQL path for SQL with no CTEs stays byte-for-byte. Those
tests are in `test_model_pure.py` and must not change.
"""
from __future__ import annotations

import pytest

from mesa_core.validate.grain_guard import (
    CODE_FANOUT_BLOCKED,
    RiskyRelationship,
    check_fanout_risk,
)

CLAIM_RISKY = RiskyRelationship(
    other_entity_name="Claim",
    other_base_table_name="ClaimRaw",
    cardinality="one_to_many",
)


def _codes(findings) -> set[str]:
    return {f.code for f in findings}


# ── The V2 shape: the related entity is inside a CTE ───────────────────────

class TestCteFanout:
    def test_an_uncollapsed_cte_blocks(self):
        """The failing test the spec asks for.

        `ClaimByPolicy` reads ClaimRaw with no GROUP BY, so it can return many
        rows per policy. Joining it to the anchor multiplies rows.
        """
        sql = """\
WITH ClaimByPolicy AS (
  SELECT Claims.PolicyID AS PolicyID, Claims.Amount AS Amount
  FROM {{ ref('ClaimRaw') }} AS Claims
)
SELECT Policy.ID, ClaimByPolicy.Amount AS Amount
FROM {{ ref('PolicyRaw') }} AS Policy
LEFT JOIN ClaimByPolicy
  ON ClaimByPolicy.PolicyID = Policy.ID
"""
        findings = check_fanout_risk(sql, [CLAIM_RISKY], warehouse="Snowflake")
        assert CODE_FANOUT_BLOCKED in _codes(findings), (
            "an uncollapsed CTE over a one-to-many entity must block")

    def test_a_collapsed_cte_passes(self):
        """The same CTE with a GROUP BY is safe — that is the V2 shape."""
        sql = """\
WITH ClaimByPolicy AS (
  SELECT Claims.PolicyID AS PolicyID, SUM(Claims.Amount) AS TotalAmount
  FROM {{ ref('ClaimRaw') }} AS Claims
  GROUP BY 1
)
SELECT Policy.ID, ClaimByPolicy.TotalAmount AS TotalAmount
FROM {{ ref('PolicyRaw') }} AS Policy
LEFT JOIN ClaimByPolicy
  ON ClaimByPolicy.PolicyID = Policy.ID
"""
        findings = check_fanout_risk(sql, [CLAIM_RISKY], warehouse="Snowflake")
        assert CODE_FANOUT_BLOCKED not in _codes(findings)

    def test_a_deduped_cte_passes(self):
        sql = """\
WITH ClaimByPolicy AS (
  SELECT DISTINCT Claims.PolicyID AS PolicyID
  FROM {{ ref('ClaimRaw') }} AS Claims
)
SELECT Policy.ID, ClaimByPolicy.PolicyID AS PolicyID
FROM {{ ref('PolicyRaw') }} AS Policy
LEFT JOIN ClaimByPolicy
  ON ClaimByPolicy.PolicyID = Policy.ID
"""
        findings = check_fanout_risk(sql, [CLAIM_RISKY], warehouse="Snowflake")
        assert CODE_FANOUT_BLOCKED not in _codes(findings)

    def test_a_filter_only_cte_over_a_one_to_many_still_blocks(self):
        """A WHERE clause is not a collapse.

        This is the shape that looks safe and isn't: the CTE filters the
        related entity but never reduces it to one row per anchor, so joining
        it still multiplies rows.
        """
        sql = """\
WITH BigClaims AS (
  SELECT Claims.PolicyID AS PolicyID, Claims.Amount AS Amount
  FROM {{ ref('ClaimRaw') }} AS Claims
  WHERE Claims.Amount > 1000
)
SELECT Policy.ID, BigClaims.Amount AS Amount
FROM {{ ref('PolicyRaw') }} AS Policy
LEFT JOIN BigClaims
  ON BigClaims.PolicyID = Policy.ID
"""
        findings = check_fanout_risk(sql, [CLAIM_RISKY], warehouse="Snowflake")
        assert CODE_FANOUT_BLOCKED in _codes(findings), (
            "a filter is not a collapse — the CTE can still return many rows "
            "per policy")


# ── The whole-file shortcut ────────────────────────────────────────────────

class TestTheWholeFileShortcut:
    def test_an_aggregate_in_one_cte_does_not_vouch_for_another(self):
        """The second half of the bug.

        `Collapsed` has a SUM, so the old whole-file check marked EVERY join
        collapsed — including the join to `Uncollapsed`, which has no collapse
        at all. One CTE's aggregate must not excuse another CTE's fan-out.
        """
        sql = """\
WITH Collapsed AS (
  SELECT Claims.PolicyID AS PolicyID, SUM(Claims.Amount) AS TotalAmount
  FROM {{ ref('ClaimRaw') }} AS Claims
  GROUP BY 1
)
, Uncollapsed AS (
  SELECT Claims.PolicyID AS PolicyID, Claims.Amount AS Amount
  FROM {{ ref('ClaimRaw') }} AS Claims
)
SELECT Policy.ID, Collapsed.TotalAmount AS TotalAmount
FROM {{ ref('PolicyRaw') }} AS Policy
LEFT JOIN Collapsed ON Collapsed.PolicyID = Policy.ID
LEFT JOIN Uncollapsed ON Uncollapsed.PolicyID = Policy.ID
"""
        findings = check_fanout_risk(sql, [CLAIM_RISKY], warehouse="Snowflake")
        assert CODE_FANOUT_BLOCKED in _codes(findings), (
            "the collapsed CTE's aggregate excused the uncollapsed one")

    def test_two_collapsed_ctes_pass(self):
        sql = """\
WITH A AS (
  SELECT Claims.PolicyID AS PolicyID, SUM(Claims.Amount) AS TotalAmount
  FROM {{ ref('ClaimRaw') }} AS Claims
  GROUP BY 1
)
, B AS (
  SELECT Claims.PolicyID AS PolicyID, COUNT(*) AS N
  FROM {{ ref('ClaimRaw') }} AS Claims
  GROUP BY 1
)
SELECT Policy.ID, A.TotalAmount AS TotalAmount
FROM {{ ref('PolicyRaw') }} AS Policy
LEFT JOIN A ON A.PolicyID = Policy.ID
LEFT JOIN B ON B.PolicyID = Policy.ID
"""
        findings = check_fanout_risk(sql, [CLAIM_RISKY], warehouse="Snowflake")
        assert CODE_FANOUT_BLOCKED not in _codes(findings)


# ── The terminal join still works ──────────────────────────────────────────

class TestTheTerminalJoinStillWorks:
    def test_a_v1_terminal_join_still_blocks(self):
        """The existing behaviour must not regress."""
        sql = (
            "SELECT Policy.ID, Claims.Amount AS Amount\n"
            "FROM {{ ref('PolicyRaw') }} AS Policy\n"
            "JOIN {{ ref('ClaimRaw') }} AS Claims ON Claims.PolicyID = Policy.ID\n"
        )
        findings = check_fanout_risk(sql, [CLAIM_RISKY], warehouse="Snowflake")
        assert CODE_FANOUT_BLOCKED in _codes(findings)

    def test_a_v1_terminal_join_with_an_aggregate_passes(self):
        sql = (
            "SELECT Policy.ID, SUM(Claims.Amount) AS Amount\n"
            "FROM {{ ref('PolicyRaw') }} AS Policy\n"
            "JOIN {{ ref('ClaimRaw') }} AS Claims ON Claims.PolicyID = Policy.ID\n"
            "GROUP BY Policy.ID\n"
        )
        findings = check_fanout_risk(sql, [CLAIM_RISKY], warehouse="Snowflake")
        assert CODE_FANOUT_BLOCKED not in _codes(findings)

    def test_no_risky_relationships_returns_nothing(self):
        sql = "SELECT Policy.ID FROM {{ ref('PolicyRaw') }} AS Policy"
        assert check_fanout_risk(sql, [], warehouse="Snowflake") == []


# ── The CTE is not joined to the anchor ────────────────────────────────────

class TestAnUnusedCteIsNotAFanout:
    def test_a_cte_that_is_never_joined_does_not_block(self):
        """A CTE that reads a one-to-many entity but never reaches the terminal
        select cannot multiply the anchor's rows."""
        sql = """\
WITH Unused AS (
  SELECT Claims.PolicyID AS PolicyID, Claims.Amount AS Amount
  FROM {{ ref('ClaimRaw') }} AS Claims
)
SELECT Policy.ID
FROM {{ ref('PolicyRaw') }} AS Policy
"""
        findings = check_fanout_risk(sql, [CLAIM_RISKY], warehouse="Snowflake")
        assert CODE_FANOUT_BLOCKED not in _codes(findings)
