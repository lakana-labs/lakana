/* lakana
description: The shop's orders from November 2025 to March 2026; generated for the tutorial.
columns:
  ordered_at: The day the order was placed.
  amount: What the customer paid, in euros.
*/
SELECT
  n * 10 + slot AS order_id,
  'C-' || lpad(CAST(n AS VARCHAR), 4, '0') AS customer_id,
  DATE '2025-11-01' + CAST((n * 37 + slot * 29) % 151 AS INTEGER) AS ordered_at,
  CAST((20 + (n * 13 + slot * 7) % 80) * 100 AS DECIMAL(10, 2)) AS amount
FROM range(1, 2001) AS customers(n), range(0, 5) AS slots(slot)
WHERE slot <= (n + 3) % 7
