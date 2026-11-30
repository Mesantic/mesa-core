-- ------------------------------------------------------------------------
-- MESA(tm) tutorial fixture -- a Mesantic LLC product -- mesantic.com
-- Copyright (c) 2026 Mesantic LLC. Licensed under the MIT License.
-- MESA(tm) and Mesantic(tm) are trademarks of Mesantic LLC.
-- ------------------------------------------------------------------------

-- Synthetic data for Lesson 1's second trap: JOIN FAN-OUT.
-- Fully synthetic and deterministic -- no real customer or dataset content.
--
-- Shape: an order can have many item rows AND many payment rows. Joining both to
-- the order multiplies every item row by the order's payment count, so a SUM over
-- the joined rows overstates revenue even though every individual row is correct.
--
-- Most orders are plain (1 item, 1 payment) on purpose: the mistake is small
-- enough to survive a casual glance, which is why it ships.

CREATE TABLE IF NOT EXISTS fanout_orders (
    order_id INTEGER PRIMARY KEY
);

CREATE TABLE IF NOT EXISTS fanout_order_items (
    order_id INTEGER,
    item_seq INTEGER,
    price DECIMAL(10, 2),
    PRIMARY KEY (order_id, item_seq)
);

CREATE TABLE IF NOT EXISTS fanout_order_payments (
    order_id INTEGER,
    payment_seq INTEGER,
    payment_value DECIMAL(10, 2),
    PRIMARY KEY (order_id, payment_seq)
);

-- Orders 1..160: one item of 100.00, one payment of 100.00 (nothing fans out).
INSERT INTO fanout_orders SELECT i FROM range(1, 161) AS t(i);
INSERT INTO fanout_order_items SELECT i, 1, 100.00 FROM range(1, 161) AS t(i);
INSERT INTO fanout_order_payments SELECT i, 1, 100.00 FROM range(1, 161) AS t(i);

-- Orders 161..166: the ones that fan out.
INSERT INTO fanout_orders VALUES (161), (162), (163), (164), (165), (166);

INSERT INTO fanout_order_items VALUES
    (161, 1, 100.00), (161, 2,  50.00),                      -- 2 items  = 150.00
    (162, 1, 200.00),                                        -- 1 item   = 200.00
    (163, 1,  80.00), (163, 2,  20.00), (163, 3, 40.00),     -- 3 items  = 140.00
    (164, 1, 300.00),                                        -- 1 item   = 300.00
    (165, 1,  60.00),                                        -- 1 item   =  60.00
    (166, 1,  90.00), (166, 2,  10.00);                      -- 2 items  = 100.00

INSERT INTO fanout_order_payments VALUES
    (161, 1, 100.00), (161, 2,  50.00),                      -- 2 payments
    (162, 1, 200.00),                                        -- 1 payment
    (163, 1,  70.00), (163, 2,  70.00),                      -- 2 payments
    (164, 1, 100.00), (164, 2, 100.00), (164, 3, 100.00),    -- 3 payments
    (165, 1,  60.00),                                        -- 1 payment
    (166, 1, 100.00);                                        -- 1 payment
