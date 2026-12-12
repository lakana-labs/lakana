/* lakana
description: Every version of every customer's plan, with what the plan costs a month.
kind: dimension
grain: One row per customer and version of their plan.
key: customer_id
write: history
valid_from: plan_since
columns:
  plan_price: What the plan costs a month, in euros.
*/
SELECT
  customer_id,
  plan,
  CASE plan WHEN 'basic' THEN 10 WHEN 'plus' THEN 20 ELSE 40 END AS plan_price,
  plan_since
FROM silver.customers
