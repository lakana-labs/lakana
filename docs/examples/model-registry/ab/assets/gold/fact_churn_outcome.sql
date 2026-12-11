/* lakana
description: What each customer who cancelled or paused did, and when; a customer who renewed has no row.
kind: fact
grain: One row per customer and event.
key: [customer_id, happened_at]
time: happened_at
columns:
  churned: True when the customer cancelled, false when they paused.
*/
SELECT
  customer_id,
  event_time AS happened_at,
  event = 'cancelled' AS churned
FROM silver.subscription_events
