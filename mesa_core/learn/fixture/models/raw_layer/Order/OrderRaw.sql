-- ------------------------------------------------------------------------
-- MESA(tm) tutorial fixture -- a Mesantic LLC product -- mesantic.com
-- Copyright (c) 2026 Mesantic LLC. Licensed under the MIT License.
-- MESA(tm) and Mesantic(tm) are trademarks of Mesantic LLC.
-- ------------------------------------------------------------------------

-- RAW ENTITY: Order
-- Grain: one row per order transaction
-- ID: hashed primary key — BASE64(SHA256('order-' || order_id))
-- Doctrine: Orders carry the Customer's SYSTEM KEY (customer_id) as-is. The
--           relationship is declared HERE as a key, never as a join, and never
--           as a second hash. The join to Customer happens at the point of
--           need — a metric's CTE, or a view — on that key.

{{ config(tags=['raw_order']) }}

SELECT
    base64(sha256('order-' || CAST(O.order_id AS VARCHAR))) AS ID,
    CAST(O.order_date AS DATE) AS OrderDate,
    O.amount AS Amount,
    -- System keys: carried as-is, never hashed. This is the relationship.
    STRUCT(
        O.customer_id AS CustomerId,
        O.source_system AS SourceSystem,
        O.order_id AS SourceOrderID
    ) AS SystemIds
FROM {{ source('tutorial', 'orders') }} AS O
