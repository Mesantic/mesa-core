-- METRIC: IsCompleted
-- Whether order has been fulfilled (OrderStatus = 'F')
-- Owner: Operations Team

SELECT
  Orders.ID
  , CASE WHEN Orders.OrderStatus = 'F' THEN TRUE ELSE FALSE END AS IsCompleted
FROM {{ ref('raw_order') }} AS Orders
