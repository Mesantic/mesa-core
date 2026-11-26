-- METRIC: TotalOrderCount
-- Total number of orders placed by the customer
-- Owner: Sales Team
--
-- SPEC_117 Z1.3 shape: Order is read through a CTE aggregated to the customer
-- grain and joined on CustomerKey. The output alias is unchanged.

WITH OrderByCustomer AS (
  SELECT
    Orders.SystemIds.CustomerKey AS CustomerKey
    , COUNT(DISTINCT Orders.ID) AS TotalOrderCount
  FROM {{ ref('raw_order') }} AS Orders
  GROUP BY 1
)
SELECT
  Customer.ID
  , COALESCE(OrderByCustomer.TotalOrderCount, 0) AS TotalOrderCount
FROM {{ ref('raw_customer') }} AS Customer
LEFT JOIN OrderByCustomer
  ON OrderByCustomer.CustomerKey = Customer.SystemIds.CustomerKey
