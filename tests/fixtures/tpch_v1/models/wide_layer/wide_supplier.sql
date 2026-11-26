-- MESA Wide Layer: Supplier Wide Table (AUTO-GENERATED)
-- No explicit column list, no logic, zero maintenance.
-- Add a metric to Supplier_Metrics/ and regenerate supplier_metrics — this table picks it up automatically.
-- Owner: CI/CD (mechanically generated, do not edit by hand)

SELECT
  Supplier.*
  , SupplierMetrics.* EXCLUDE (ID)
FROM {{ ref('raw_supplier') }} AS Supplier
JOIN {{ ref('supplier_metrics') }} AS SupplierMetrics
  ON Supplier.ID = SupplierMetrics.ID
