-- METRIC: AverageLeadTime
-- Average number of days from order date to ship date for items from this supplier
-- Owner: Supply Chain Team

SELECT
  LineItem.SupplierID AS ID
  , CASE
      WHEN COUNT(*) > 0
      THEN ROUND(AVG(CAST(LineItem.ShipDate - Orders.OrderDate AS INT)), 1)
      ELSE NULL
    END AS AverageLeadTime
FROM {{ ref('raw_lineitem') }} AS LineItem
LEFT JOIN {{ ref('raw_order') }} AS Orders
  ON LineItem.OrderID = Orders.ID
GROUP BY LineItem.SupplierID
