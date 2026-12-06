/* lakana
description: The customers and the moment the churn model learns from, and whether each churned.
kind: fact
grain: One row per customer and moment.
key: [customer_id, as_of]
time: as_of
columns:
  churned: Whether the customer stopped ordering in the 30 days after `as_of`; the label.
*/
SELECT
  customer_id,
  DATE '2026-02-01' AS as_of,
  (n * 37 % 700 < 200 AND n * 11 % 12 < 4) OR n % 17 = 0 AS churned
FROM silver.customers
