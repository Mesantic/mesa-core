-- METRIC: AverageLeadTime
-- Average number of days from order date to ship date for items from this supplier
-- Owner: Supply Chain Team
--
-- SPEC_117 Z1.4 shape for P3 (multi-entity): one CTE reads LineItem and Order
-- and aggregates to the supplier grain. METRIC-004 reports it at info — allowed,
-- because AVG doesn't roll up through an intermediate grain.

WITH LeadTimeBySupplier AS (
  SELECT
    LineItem.SystemIds.SuppKey AS SuppKey
    , CASE
        WHEN COUNT(*) > 0
        THEN ROUND(AVG(CAST(LineItem.ShipDate - Orders.OrderDate AS INT)), 1)
        ELSE NULL
      END AS AverageLeadTime
  FROM {{ ref('raw_lineitem') }} AS LineItem
  LEFT JOIN {{ ref('raw_order') }} AS Orders
    ON LineItem.SystemIds.OrderKey = Orders.SystemIds.OrderKey
  GROUP BY 1
)
SELECT
  Supplier.ID
  , LeadTimeBySupplier.AverageLeadTime AS AverageLeadTime
FROM {{ ref('raw_supplier') }} AS Supplier
LEFT JOIN LeadTimeBySupplier
  ON LeadTimeBySupplier.SuppKey = Supplier.SystemIds.SuppKey
