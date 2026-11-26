/*
  RAW LAYER: LineItem (TPC-H)

  Purpose: Identity encapsulation for LineItem entities.
  A LineItem is a single product line within an Order — identified by
  a composite key (order + line number). Declares what a LineItem IS:
  quantity, pricing, return state, and shipping logistics.

  Rule: No business logic. Column selection, identity hashing, and
  STRUCT organization only. Derived metrics (net value, return rate,
  days-to-ship) belong in Metric Layer.

  Source Systems:
    - tpch.lineitem  — individual order line (product, pricing, shipping, status)
*/

SELECT

  -- Canonical Entity ID (stable composite hash: order + line number)
  base64(from_hex(sha256(CAST(LineItem.l_orderkey AS VARCHAR) || '-' || CAST(LineItem.l_linenumber AS VARCHAR)))) AS ID

  -- Core Identity
  , LineItem.l_linenumber    AS LineNumber
  , LineItem.l_quantity      AS Quantity
  , LineItem.l_extendedprice AS ExtendedPrice
  , LineItem.l_discount      AS Discount
  , LineItem.l_tax           AS Tax
  , LineItem.l_returnflag    AS ReturnFlag
  , LineItem.l_linestatus    AS LineStatus

  -- Key Dates
  , LineItem.l_shipdate    AS ShipDate
  , LineItem.l_commitdate  AS CommitDate
  , LineItem.l_receiptdate AS ReceiptDate

  -- Pricing Details (STRUCT — all line item financial fields grouped)
  -- Derived net value and discount totals belong in Metric Layer
  , {
      'ExtendedPrice': LineItem.l_extendedprice,
      'Discount': LineItem.l_discount,
      'Tax': LineItem.l_tax,
      'NetPrice': ROUND(LineItem.l_extendedprice * (1 - LineItem.l_discount) * (1 + LineItem.l_tax), 2)
    } AS Pricing

  -- Shipping Details (STRUCT — logistics fields grouped)
  , {
      'ShipDate': LineItem.l_shipdate,
      'CommitDate': LineItem.l_commitdate,
      'ReceiptDate': LineItem.l_receiptdate,
      'ShipMode': LineItem.l_shipmode,
      'Instructions': LineItem.l_shipinstruct
    } AS Shipping

  -- Source System Keys (STRUCT — for traceability only)
  , {
      'OrderKey':   LineItem.l_orderkey,
      'PartKey':    LineItem.l_partkey,
      'SuppKey':    LineItem.l_suppkey,
      'LineNumber': LineItem.l_linenumber
    } AS SourceKeys

  -- System keys — carried as-is, never hashed. OrderKey, PartKey and SuppKey
  -- are the references to Order, Part and Supplier; LineNumber completes this
  -- entity's own composite natural key. A metric that needs one of those
  -- entities reads it through a CTE joined on the key; this raw never joins it.
  , {
      'OrderKey':   LineItem.l_orderkey,
      'PartKey':    LineItem.l_partkey,
      'SuppKey':    LineItem.l_suppkey,
      'LineNumber': LineItem.l_linenumber
    } AS SystemIds

  -- Relational IDs — links to Order, Part, and Supplier Raw Layer entities
  , base64(from_hex(sha256(CAST(LineItem.l_orderkey AS VARCHAR)))) AS OrderID
  , base64(from_hex(sha256(CAST(LineItem.l_partkey AS VARCHAR))))  AS PartID
  , base64(from_hex(sha256(CAST(LineItem.l_suppkey AS VARCHAR))))  AS SupplierID

  -- Audit
  , CURRENT_TIMESTAMP AS _loaded_at

FROM {{ source('tpch', 'lineitem') }} AS LineItem
WHERE LineItem.l_orderkey IS NOT NULL
