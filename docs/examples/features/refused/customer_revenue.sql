/* lakana
description: Each customer's revenue per day, known once the day is over.
kind: feature
grain: One row per customer and day.
key: [customer_id, event_time]
time: event_time
*/
SELECT
  customer_id,
  CAST(ordered_at + INTERVAL 1 DAY AS TIMESTAMP) AS event_time,
  SUM(amount) AS revenue
FROM silver.orders
GROUP BY customer_id, ordered_at
