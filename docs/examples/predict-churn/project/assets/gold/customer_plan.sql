/* lakana
description: What each customer's plan costs a month, with every earlier price kept.
kind: feature
grain: One row per customer and version of their plan.
key: customer_id
write: history
valid_from: plan_from
columns:
  plan_price: What the customer's plan costs a month, in euros.
*/
SELECT customer_id, CAST(plan_price AS DOUBLE) AS plan_price, valid_from AS plan_from
FROM gold.dim_customer
WHERE is_current
