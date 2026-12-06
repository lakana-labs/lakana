/* lakana
description: The shop's customers, generated for the example.
kind: dimension
grain: One row per customer.
key: customer_id
*/
SELECT
  'C-' || lpad(CAST(n AS VARCHAR), 4, '0') AS customer_id,
  n,
  n % 3 + 1 AS plan
FROM range(1, 2001) AS numbers(n)
