-- MESA Wide Layer: Order Wide Table (AUTO-GENERATED)
-- No explicit column list, no logic, zero maintenance.
-- Add a metric to Order_Metrics/ and regenerate order_metrics — this table picks it up automatically.
-- Owner: CI/CD (mechanically generated, do not edit by hand)

SELECT
  Orders.*
  , OrderMetrics.* EXCLUDE (ID)
FROM {{ ref('raw_order') }} AS Orders
JOIN {{ ref('order_metrics') }} AS OrderMetrics
  ON Orders.ID = OrderMetrics.ID
