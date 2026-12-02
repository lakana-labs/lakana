/* lakana
description: Each customer's segment, with every earlier segment kept.
kind: feature
grain: One row per customer and version of their segment.
key: customer_id
write: history
*/
SELECT customer_id, CASE WHEN SUM(amount) >= 100 THEN 'large' ELSE 'small' END AS segment
FROM silver.orders
GROUP BY customer_id
