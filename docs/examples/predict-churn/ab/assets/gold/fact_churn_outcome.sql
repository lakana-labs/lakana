/* lakana
description: Each customer who cancelled, and when; a customer who stayed has no row.
kind: fact
grain: One row per customer and cancellation.
key: [customer_id, happened_at]
time: happened_at
columns:
  churned: Always true, as only a customer who cancelled has a row.
*/
SELECT customer_id, cancelled_at AS happened_at, true AS churned
FROM silver.cancellations
