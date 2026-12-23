/* lakana
description: The customers and moments the churn model learns from, and whether each churned.
kind: fact
grain: One row per customer and moment.
key: [customer_id, as_of]
time: as_of
columns:
  as_of: The moment the model looks from, the first of February or of March 2026.
  churned: Whether the customer placed no order in the 30 days from `as_of`; the label.
*/
SELECT
  c.customer_id,
  m.as_of,
  count(o.order_id) = 0 AS churned
FROM gold.dim_customer AS c
CROSS JOIN (VALUES (DATE '2026-02-01'), (DATE '2026-03-01')) AS m(as_of)
LEFT JOIN gold.fact_orders AS o
  ON o.customer_id = c.customer_id
  AND o.ordered_at >= m.as_of
  AND o.ordered_at < m.as_of + INTERVAL 30 DAY
WHERE c.is_current
GROUP BY c.customer_id, m.as_of
