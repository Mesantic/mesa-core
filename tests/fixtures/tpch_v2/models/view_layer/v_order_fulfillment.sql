-- MESA View Layer: Order Fulfillment View
-- Focused on order execution metrics, joins Order + LineItem via Wide tables
-- Used by Operations and Supply Chain teams
-- Owner: Supply Chain Team
--
-- SPEC_117 Z1.5 shape: the two wides are joined on the system key rather than
-- the hashed link, and the IDs the view exposes are each wide's own ID.

SELECT
  WideOrder.ID                            AS OrderID
  , WideOrder.SystemIds.CustomerKey       AS CustomerKey
  , WideOrder.OrderDate                   AS OrderDate
  , WideOrder.OrderStatus                 AS OrderStatus
  , WideOrder.TotalPrice                  AS TotalPrice
  , WideOrder.OrderPriority               AS OrderPriority
  , WideOrder.TotalLineItems              AS TotalLineItems
  , WideOrder.TotalLineItemValue          AS TotalLineItemValue
  , WideOrder.DaysToDelivery              AS DaysToDelivery
  , WideOrder.IsCompleted                 AS IsCompleted
  , WideOrder.AvgLineItemDiscount         AS AvgLineItemDiscount
  , COUNT(DISTINCT WideLineItem.ID)       AS NumberOfLineItemsFulfilled
  , SUM(IF(WideLineItem.IsShipped, 1, 0)) AS NumberOfShippedLineItems
  , AVG(WideLineItem.DaysFromCommitToShip) AS AverageDaysFromCommitToShip
FROM {{ ref('wide_order') }} AS WideOrder
LEFT JOIN {{ ref('wide_lineitem') }} AS WideLineItem
    ON WideOrder.SystemIds.OrderKey = WideLineItem.SystemIds.OrderKey
GROUP BY
  WideOrder.ID, WideOrder.SystemIds.CustomerKey, WideOrder.OrderDate,
  WideOrder.OrderStatus, WideOrder.TotalPrice, WideOrder.OrderPriority,
  WideOrder.TotalLineItems, WideOrder.TotalLineItemValue,
  WideOrder.DaysToDelivery, WideOrder.IsCompleted,
  WideOrder.AvgLineItemDiscount
ORDER BY WideOrder.OrderDate DESC
