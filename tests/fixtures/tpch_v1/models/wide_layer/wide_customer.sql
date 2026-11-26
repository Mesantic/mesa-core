-- MESA Wide Layer: Customer Wide Table (AUTO-GENERATED)
-- No explicit column list, no logic, zero maintenance.
-- Add a metric to Customer_Metrics/ and regenerate customer_metrics — this table picks it up automatically.
-- Owner: CI/CD (mechanically generated, do not edit by hand)

SELECT
  Customer.*
  , CustomerMetrics.* EXCLUDE (ID)
FROM {{ ref('raw_customer') }} AS Customer
JOIN {{ ref('customer_metrics') }} AS CustomerMetrics
  ON Customer.ID = CustomerMetrics.ID
