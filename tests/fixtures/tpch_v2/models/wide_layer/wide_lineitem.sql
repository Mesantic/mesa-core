-- MESA Wide Layer: LineItem Wide Table (AUTO-GENERATED)
-- No explicit column list, no logic, zero maintenance.
-- Add a metric to LineItem_Metrics/ and regenerate lineitem_metrics — this table picks it up automatically.
-- Owner: CI/CD (mechanically generated, do not edit by hand)

SELECT
  LineItem.*
  , LineItemMetrics.* EXCLUDE (ID)
FROM {{ ref('raw_lineitem') }} AS LineItem
JOIN {{ ref('lineitem_metrics') }} AS LineItemMetrics
  ON LineItem.ID = LineItemMetrics.ID
