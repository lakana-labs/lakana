/* lakana
description: Every order the shop took.
kind: fact
grain: One row per order.
key: order_id
time: ordered_at
*/
SELECT order_id, customer_id, ordered_at, amount FROM silver.orders
