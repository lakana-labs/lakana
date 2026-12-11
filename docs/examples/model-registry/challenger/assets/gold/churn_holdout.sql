/* lakana
description: Customers the churn model never trained on, a month later, and whether each churned.
kind: fact
grain: One row per customer and moment.
key: [customer_id, as_of]
time: as_of
columns:
  churned: Whether the customer stopped ordering in the 30 days after `as_of`; the label.
*/
SELECT
  customer_id,
  DATE '2026-03-01' AS as_of,
  (n * 37 % 700 < 220 AND n * 11 % 13 < 4) OR n % 19 = 0 AS churned
FROM silver.customers
WHERE n % 10 = 0
