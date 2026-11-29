/* lakana
description: Each customer's revenue, from the day it was counted.
kind: feature
grain: One row per customer and day.
key: [customer_id, event_time]
time: event_time
write: append
watermark: event_time
*/
SELECT customer_id, ordered_at AS event_time, SUM(amount) AS revenue
FROM silver.orders
GROUP BY customer_id, ordered_at
