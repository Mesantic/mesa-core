-- MESA View Layer: Order Fulfillment View
-- Focused on order execution metrics, joins Order + LineItem via Wide tables
-- Used by Operations and Supply Chain teams
-- Owner: Supply Chain Team

SELECT
  WideOrder.ID                            AS OrderID
  , WideOrder.CustomerID                  AS CustomerID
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
    ON WideOrder.ID = WideLineItem.OrderID
GROUP BY
  WideOrder.ID, WideOrder.CustomerID, WideOrder.OrderDate,
  WideOrder.OrderStatus, WideOrder.TotalPrice, WideOrder.OrderPriority,
  WideOrder.TotalLineItems, WideOrder.TotalLineItemValue,
  WideOrder.DaysToDelivery, WideOrder.IsCompleted,
  WideOrder.AvgLineItemDiscount
ORDER BY WideOrder.OrderDate DESC
