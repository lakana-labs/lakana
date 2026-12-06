/* lakana
description: What the churn model knows about each customer, from the start of the year.
kind: feature
grain: One row per customer and day the values were known.
key: customer_id
time: known_at
*/
SELECT
  customer_id,
  TIMESTAMP '2026-01-01 00:00:00' AS known_at,
  CAST(n * 37 % 700 AS DOUBLE) AS tenure_days,
  CAST(n * 11 % 12 AS DOUBLE) AS orders_90d,
  CAST(plan * 10 AS DOUBLE) AS plan_price
FROM silver.customers
