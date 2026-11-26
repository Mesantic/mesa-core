/*
  RAW LAYER: Customer (TPC-H)

  Purpose: Identity encapsulation for Customer entities.
  Declares what a Customer IS — establishes canonical entity ID,
  all source attributes organized into STRUCTs, and relational links.
  Nothing downstream touches a source table directly — all metrics
  reference customer_id from this layer.

  Rule: No business logic. Column selection, identity hashing, and
  STRUCT organization only. All derived classifications belong in Metric Layer.

  Source Systems:
    - tpch.customer  — core customer record (name, segment, balance, nation)
*/

SELECT

  -- Canonical Entity ID (stable hash of source key — SHA256 → base64, SPEC_70)
  base64(from_hex(sha256(CAST(Customer.c_custkey AS VARCHAR)))) AS ID

  -- Core Identity
  , Customer.c_custkey    AS SourceKey
  , Customer.c_name       AS CustomerName
  , Customer.c_mktsegment AS MarketSegment
  , Customer.c_acctbal    AS AccountBalance
  , Customer.c_nationkey  AS NationKey

  -- Contact Info (STRUCT — groups address and phone)
  , {
      'Phone':    Customer.c_phone,
      'Address':  Customer.c_address,
      'Comment':  Customer.c_comment
    } AS Contact

  -- Segment Profile (STRUCT — demographic and commercial grouping)
  -- Derived risk and value classifications belong in Metric Layer
  , {
      'Segment':        Customer.c_mktsegment,
      'AccountBalance': Customer.c_acctbal,
      'NationKey':      Customer.c_nationkey
    } AS SegmentProfile

  -- Source System Keys (STRUCT — for traceability only, not for business logic)
  , {
      'CustomerKey': Customer.c_custkey
    } AS SourceKeys

  -- System keys — carried as-is, never hashed. CustomerKey is this entity's own
  -- key. A metric that needs Customer reads it through a CTE joined on this key.
  , {
      'CustomerKey': Customer.c_custkey
    } AS SystemIds

  -- Audit
  , CURRENT_TIMESTAMP AS _loaded_at

FROM {{ source('tpch', 'customer') }} AS Customer
WHERE Customer.c_custkey IS NOT NULL
