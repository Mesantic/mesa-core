-- METRIC: TotalOrderCount
-- Total number of orders placed by the customer
-- Owner: Sales Team

SELECT
  Customer.ID
  , COALESCE(COUNT(DISTINCT Orders.ID), 0) AS TotalOrderCount
FROM {{ ref('raw_customer') }} AS Customer
LEFT JOIN {{ ref('raw_order') }} AS Orders
  ON Customer.ID = Orders.CustomerID
GROUP BY Customer.ID
