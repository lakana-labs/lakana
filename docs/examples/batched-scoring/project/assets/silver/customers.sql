/* lakana
description: Customers with their segment and monthly spend, generated for the example.
*/
SELECT
  range AS customer_id,
  range % 5 AS segment,
  CAST((range * 37) % 1000 AS DOUBLE) / 10 AS monthly_spend
FROM range(2500)
