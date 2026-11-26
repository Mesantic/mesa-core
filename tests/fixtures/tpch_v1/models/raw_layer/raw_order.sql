/*
  RAW LAYER: Order (TPC-H)

  Purpose: Identity encapsulation for Order entities.
  Declares what an Order IS — establishes canonical order ID,
  all source attributes organized into STRUCTs, and the relational
  CustomerID link to the Customer Raw Layer entity.

  Rule: No business logic. Column selection, identity hashing, and
  STRUCT organization only. Derived metrics (fulfillment status,
  discount totals) belong in Metric Layer.

  Source Systems:
    - tpch.orders  — order header record (status, price, dates, priority)
*/

SELECT

  -- Canonical Entity ID (stable hash of source key)
  base64(from_hex(sha256(CAST(Orders.o_orderkey AS VARCHAR)))) AS ID

  -- Core Identity
  , Orders.o_orderkey      AS SourceKey
  , Orders.o_orderstatus   AS OrderStatus
  , Orders.o_totalprice    AS TotalPrice
  , Orders.o_orderdate     AS OrderDate
  , Orders.o_orderpriority AS OrderPriority
  , Orders.o_shippriority  AS ShipPriority
  , Orders.o_clerk         AS ClerkID

  -- Order Classification (STRUCT — status, priority, and routing fields)
  , {
      'Status':       Orders.o_orderstatus,
      'Priority':     Orders.o_orderpriority,
      'ShipPriority': Orders.o_shippriority,
      'Comment':      Orders.o_comment
    } AS OrderDetails

  -- Source System Keys (STRUCT — for traceability only)
  , {
      'OrderKey':    Orders.o_orderkey,
      'CustomerKey': Orders.o_custkey
    } AS SourceKeys

  -- System keys — carried as-is, never hashed. OrderKey is this entity's own
  -- key; CustomerKey is the reference to Customer. A metric that needs Customer
  -- reads it through a CTE joined on CustomerKey; this raw never joins it.
  , {
      'OrderKey':    Orders.o_orderkey,
      'CustomerKey': Orders.o_custkey
    } AS SystemIds

  -- Relational ID — links to Customer Raw Layer entity
  , base64(from_hex(sha256(CAST(Orders.o_custkey AS VARCHAR)))) AS CustomerID

  -- Audit
  , CURRENT_TIMESTAMP AS _loaded_at

FROM {{ source('tpch', 'orders') }} AS Orders
WHERE Orders.o_orderkey IS NOT NULL
