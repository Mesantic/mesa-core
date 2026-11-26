-- METRIC: TotalDistinctOrders
-- Total number of distinct orders that included this part
-- Owner: Product Team
--
-- SPEC_117 Z1.4 shape for P1: the anchor (Part) is now in the terminal FROM,
-- and LineItem is read through a CTE aggregated to the part grain and joined on
-- PartKey. The output alias is unchanged.

WITH LineItemByPart AS (
  SELECT
    LineItem.SystemIds.PartKey AS PartKey
    , COUNT(DISTINCT LineItem.SystemIds.OrderKey) AS TotalDistinctOrders
  FROM {{ ref('raw_lineitem') }} AS LineItem
  GROUP BY 1
)
SELECT
  Part.ID
  , COALESCE(LineItemByPart.TotalDistinctOrders, 0) AS TotalDistinctOrders
FROM {{ ref('raw_part') }} AS Part
LEFT JOIN LineItemByPart
  ON LineItemByPart.PartKey = Part.SystemIds.PartKey
