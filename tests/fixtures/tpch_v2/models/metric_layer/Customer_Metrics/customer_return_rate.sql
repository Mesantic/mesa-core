-- METRIC: ReturnRate
-- Percentage of line items returned (ReturnFlag = 'R') out of all line items
-- Range: 0.0 to 100.0 (percentage)
-- Owner: Sales Team
--
-- SPEC_117 Z1.3 shape: a multi-hop metric (Customer -> Order -> LineItem).
-- One CTE reads both non-anchor entities and aggregates to the customer grain,
-- which is METRIC-004 (info) — AVG and COUNT DISTINCT don't roll up through an
-- intermediate grain, so splitting it into two CTEs would change the number.

WITH LineItemByCustomer AS (
  SELECT
    Orders.SystemIds.CustomerKey AS CustomerKey
    , COUNT(LineItem.ID) AS LineItemCount
    , COUNT(CASE WHEN LineItem.ReturnFlag = 'R' THEN 1 END) AS ReturnedCount
  FROM {{ ref('raw_lineitem') }} AS LineItem
  LEFT JOIN {{ ref('raw_order') }} AS Orders
    ON LineItem.SystemIds.OrderKey = Orders.SystemIds.OrderKey
  GROUP BY 1
)
SELECT
  Customer.ID
  , CASE
      WHEN COALESCE(LineItemByCustomer.LineItemCount, 0) = 0 THEN 0.0
      ELSE ROUND(
        LineItemByCustomer.ReturnedCount * 100.0
        / LineItemByCustomer.LineItemCount, 2
      )
    END AS ReturnRate
FROM {{ ref('raw_customer') }} AS Customer
LEFT JOIN LineItemByCustomer
  ON LineItemByCustomer.CustomerKey = Customer.SystemIds.CustomerKey
