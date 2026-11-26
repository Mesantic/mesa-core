/*
  RAW LAYER: Part (TPC-H)

  Purpose: Identity encapsulation for Part (product) entities.
  Declares what a Part IS — establishes canonical part ID, product
  classification attributes organized into STRUCTs, and retail pricing.
  Nothing downstream touches the source table — all metrics reference
  part_id from this layer.

  Rule: No business logic. Column selection, identity hashing, and
  STRUCT organization only. Derived metrics (popularity, revenue,
  average transaction price) belong in Metric Layer.

  Source Systems:
    - tpch.part  — product catalog (name, brand, type, size, pricing)
*/

SELECT

  -- Canonical Entity ID (stable hash of source key)
  base64(from_hex(sha256(CAST(Part.p_partkey AS VARCHAR)))) AS ID

  -- Core Identity
  , Part.p_partkey     AS SourceKey
  , Part.p_name        AS PartName
  , Part.p_brand       AS Brand
  , Part.p_type        AS PartType
  , Part.p_size        AS PartSize
  , Part.p_retailprice AS RetailPrice

  -- Product Specification (STRUCT — classification and manufacturing attributes)
  , {
      'Name': Part.p_name,
      'Brand': Part.p_brand,
      'Type': Part.p_type,
      'Size': Part.p_size,
      'Container': Part.p_container,
      'Manufacturer': Part.p_mfgr
    } AS ProductSpec

  -- Pricing (STRUCT — price attributes; derived discount metrics in Metric Layer)
  , {
      'RetailPrice': Part.p_retailprice,
      'Comment':     Part.p_comment
    } AS Pricing

  -- Source System Keys (STRUCT — for traceability only)
  , {
      'PartKey': Part.p_partkey
    } AS SourceKeys

  -- System keys — carried as-is, never hashed. PartKey is this entity's own key.
  -- A metric that needs Part reads it through a CTE joined on this key.
  , {
      'PartKey': Part.p_partkey
    } AS SystemIds

  -- Audit
  , CURRENT_TIMESTAMP AS _loaded_at

FROM {{ source('tpch', 'part') }} AS Part
WHERE Part.p_partkey IS NOT NULL
