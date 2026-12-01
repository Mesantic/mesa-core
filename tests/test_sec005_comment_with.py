"""MESA-SEC-005 must not mistake the word 'with' in a header comment for a WITH clause."""
from __future__ import annotations

from mesa_core.validate.security_rules import scan_metric_left_join

CTE_BODY = (
    "WITH C AS (\n"
    "  SELECT D.K AS K, SUM(D.V) AS V\n"
    "  FROM {{ ref('raw_c') }} AS D\n"
    "  LEFT JOIN {{ ref('raw_e') }} AS E ON D.K = E.K\n"
    "  GROUP BY 1\n"
    ")\n"
    "SELECT A.ID, C.V\n"
    "FROM {{ ref('raw_a') }} AS A\n"
    "LEFT JOIN C ON C.K = A.K\n"
)


def test_a_cte_left_join_passes_when_a_comment_says_with():
    sql = "-- METRIC: X\n-- Total discount with tax (rounded)\n-- Owner: T\n\n" + CTE_BODY
    assert scan_metric_left_join(sql) == []


def test_a_paren_in_a_comment_does_not_unbalance_the_scan():
    sql = "-- METRIC: X\n-- see note (unclosed\n-- Owner: T\n\n" + CTE_BODY
    assert scan_metric_left_join(sql) == []


def test_a_terminal_left_join_still_fires_with_a_with_comment():
    sql = ("-- METRIC: X\n-- Total with tax\n-- Owner: T\n\n"
           "SELECT A.ID, B.V FROM {{ ref('raw_a') }} AS A\n"
           "LEFT JOIN {{ ref('raw_b') }} AS B ON A.ID = B.ID\n")
    assert len(scan_metric_left_join(sql)) == 1
