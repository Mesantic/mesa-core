-- MESA Wide Layer: Part Wide Table (AUTO-GENERATED)
-- No explicit column list, no logic, zero maintenance.
-- Add a metric to Part_Metrics/ and regenerate part_metrics — this table picks it up automatically.
-- Owner: CI/CD (mechanically generated, do not edit by hand)

SELECT
  Part.*
  , PartMetrics.* EXCLUDE (ID)
FROM {{ ref('raw_part') }} AS Part
JOIN {{ ref('part_metrics') }} AS PartMetrics
  ON Part.ID = PartMetrics.ID
