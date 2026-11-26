-- METRIC: TotalDistinctOrders
-- Total number of distinct orders that included this part
-- Owner: Product Team

SELECT
  LineItem.PartID AS ID
  , COUNT(DISTINCT LineItem.OrderID) AS TotalDistinctOrders
FROM {{ ref('raw_lineitem') }} AS LineItem
GROUP BY LineItem.PartID
