-- METRIC: DaysSinceLastOrder
-- Days from customer's most recent order to the latest order date in the dataset
-- Owner: Sales Team

SELECT
  Customer.ID
  , datediff('day', MAX(Orders.OrderDate), (SELECT MAX(OrderDate) FROM {{ ref('raw_order') }}))
      AS DaysSinceLastOrder
FROM {{ ref('raw_customer') }} AS Customer
LEFT JOIN {{ ref('raw_order') }} AS Orders
  ON Customer.ID = Orders.CustomerID
GROUP BY Customer.ID
