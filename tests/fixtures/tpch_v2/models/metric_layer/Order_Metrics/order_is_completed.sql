-- METRIC: IsCompleted
-- Whether order has been fulfilled (OrderStatus = 'F')
-- Owner: Operations Team
--
-- SPEC_117 Z1.2 shape: P0 (own-only). Reads nothing but its own anchor, so the
-- migration does not touch it. Included so the fixture proves the checks stay
-- quiet on a metric that never crosses the boundary.

SELECT
  Orders.ID
  , CASE WHEN Orders.OrderStatus = 'F' THEN TRUE ELSE FALSE END AS IsCompleted
FROM {{ ref('raw_order') }} AS Orders
