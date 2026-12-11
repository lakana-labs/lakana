/* lakana
description: Whether each customer churned, from the day they cancelled or renewed.
kind: fact
grain: One row per customer and outcome.
key: [customer_id, happened_at]
time: happened_at
columns:
  churned: True when the customer cancelled, false when they renewed.
*/
SELECT
  customer_id,
  event_time AS happened_at,
  event = 'cancelled' AS churned
FROM silver.subscription_events
