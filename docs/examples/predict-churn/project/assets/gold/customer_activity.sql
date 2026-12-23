/* lakana
description: How much each customer ordered in the 90 days before the first of each month.
kind: feature
grain: One row per customer and month.
key: customer_id
time: known_at
columns:
  known_at: The first of the month, when the 90 days before it are complete.
  orders_90d: How many orders the customer placed in those 90 days.
  revenue_90d: What those orders came to, in euros.
*/
SELECT
  c.customer_id,
  m.known_at,
  CAST(count(o.order_id) AS DOUBLE) AS orders_90d,
  CAST(coalesce(sum(o.amount), 0) AS DOUBLE) AS revenue_90d
FROM (SELECT DISTINCT customer_id FROM gold.fact_orders) AS c
CROSS JOIN (
  VALUES (DATE '2026-01-01'), (DATE '2026-02-01'), (DATE '2026-03-01'), (DATE '2026-04-01')
) AS m(known_at)
LEFT JOIN gold.fact_orders AS o
  ON o.customer_id = c.customer_id
  AND o.ordered_at >= m.known_at - INTERVAL 90 DAY
  AND o.ordered_at < m.known_at
GROUP BY c.customer_id, m.known_at
