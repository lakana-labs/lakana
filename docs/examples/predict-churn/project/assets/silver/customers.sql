/* lakana
description: The shop's customers and their plans, as the CRM exports them; generated for the tutorial.
kind: dimension
grain: One row per customer.
key: customer_id
columns:
  plan: The customer's plan, basic, plus or pro.
  plan_since: The day the customer's current plan started.
*/
SELECT
  'C-' || lpad(CAST(n AS VARCHAR), 4, '0') AS customer_id,
  CASE n % 3 WHEN 0 THEN 'basic' WHEN 1 THEN 'plus' ELSE 'pro' END AS plan,
  DATE '2025-10-01' AS plan_since
FROM range(1, 2001) AS customers(n)
