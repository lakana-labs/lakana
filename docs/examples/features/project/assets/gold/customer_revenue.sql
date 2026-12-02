/* lakana
description: Each customer's revenue per day, known once the day is over.
kind: feature
grain: One row per customer and day.
key: customer_id
time: event_time
columns:
  event_time: When the day's revenue was known, the midnight after the day it counts.
*/
SELECT
  customer_id,
  CAST(ordered_at + INTERVAL 1 DAY AS TIMESTAMP) AS event_time,
  SUM(amount) AS revenue
FROM silver.orders
GROUP BY customer_id, ordered_at
