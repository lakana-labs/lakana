/* lakana
description: Each customer's revenue, on the day it was counted.
kind: feature
grain: One row per customer and day.
key: customer_id
time: day
*/
SELECT customer_id, ordered_at AS day, SUM(amount) AS revenue
FROM silver.orders
GROUP BY customer_id, ordered_at
