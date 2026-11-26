/*
  RAW LAYER: Supplier (TPC-H)

  Purpose: Identity encapsulation for Supplier entities.
  Declares what a Supplier IS — establishes canonical supplier ID,
  contact and profile attributes organized into STRUCTs, and account
  balance. Nothing downstream touches the source table — all metrics
  reference supplier_id from this layer.

  Rule: No business logic. Column selection, identity hashing, and
  STRUCT organization only. Derived metrics (on-time rate, lead time,
  total revenue) belong in Metric Layer.

  Source Systems:
    - tpch.supplier  — supplier record (name, address, phone, balance, nation)
*/

SELECT

  -- Canonical Entity ID (stable hash of source key)
  base64(from_hex(sha256(CAST(Supplier.s_suppkey AS VARCHAR)))) AS ID

  -- Core Identity
  , Supplier.s_suppkey   AS SourceKey
  , Supplier.s_name      AS SupplierName
  , Supplier.s_acctbal   AS AccountBalance
  , Supplier.s_nationkey AS NationKey

  -- Contact Info (STRUCT — groups address, phone, and notes)
  , {
      'Phone':   Supplier.s_phone,
      'Address': Supplier.s_address,
      'Comment': Supplier.s_comment
    } AS Contact

  -- Supplier Profile (STRUCT — commercial and geographic attributes)
  -- Derived performance metrics (lead time, on-time rate) belong in Metric Layer
  , {
      'AccountBalance': Supplier.s_acctbal,
      'NationKey':      Supplier.s_nationkey
    } AS SupplierProfile

  -- Source System Keys (STRUCT — for traceability only)
  , {
      'SuppKey': Supplier.s_suppkey
    } AS SourceKeys

  -- System keys — carried as-is, never hashed. SuppKey is this entity's own key.
  -- A metric that needs Supplier reads it through a CTE joined on this key.
  , {
      'SuppKey': Supplier.s_suppkey
    } AS SystemIds

  -- Audit
  , CURRENT_TIMESTAMP AS _loaded_at

FROM {{ source('tpch', 'supplier') }} AS Supplier
WHERE Supplier.s_suppkey IS NOT NULL
