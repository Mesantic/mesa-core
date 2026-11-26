-- METRIC: DaysSinceLastOrder
-- Days from customer's most recent order to the latest order date in the dataset
-- Owner: Sales Team
--
-- SPEC_117 Z1.3 shape for P4: the global scalar is a NAMED CTE joined with
-- CROSS JOIN (METRIC-005, info), and the per-customer aggregate is a second CTE
-- joined on the system key.

WITH LatestOrderDate AS (
  SELECT MAX(Orders.OrderDate) AS MaxOrderDate
  FROM {{ ref('raw_order') }} AS Orders
)
, OrderByCustomer AS (
  SELECT
    Orders.SystemIds.CustomerKey AS CustomerKey
    , MAX(Orders.OrderDate) AS LastOrderDate
  FROM {{ ref('raw_order') }} AS Orders
  GROUP BY 1
)
SELECT
  Customer.ID
  , datediff('day', OrderByCustomer.LastOrderDate, LatestOrderDate.MaxOrderDate)
      AS DaysSinceLastOrder
FROM {{ ref('raw_customer') }} AS Customer
LEFT JOIN OrderByCustomer
  ON OrderByCustomer.CustomerKey = Customer.SystemIds.CustomerKey
CROSS JOIN LatestOrderDate
