-- METRIC: ReturnRate
-- Percentage of line items returned (ReturnFlag = 'R') out of all line items
-- Range: 0.0 to 100.0 (percentage)
-- Owner: Sales Team

SELECT
  Customer.ID
  , CASE
      WHEN COUNT(LineItem.ID) = 0 THEN 0.0
      ELSE ROUND(
        COUNT(CASE WHEN LineItem.ReturnFlag = 'R' THEN 1 END) * 100.0
        / COUNT(LineItem.ID), 2
      )
    END AS ReturnRate
FROM {{ ref('raw_customer') }} AS Customer
LEFT JOIN {{ ref('raw_order') }} AS Orders
  ON Customer.ID = Orders.CustomerID
LEFT JOIN {{ ref('raw_lineitem') }} AS LineItem
  ON Orders.ID = LineItem.OrderID
GROUP BY Customer.ID
