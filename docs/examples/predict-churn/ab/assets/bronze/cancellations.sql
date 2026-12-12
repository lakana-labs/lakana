/* lakana
description: The subscriptions cancelled in April 2026, as the billing system sends them; generated for the tutorial.
columns:
  customer_id: The customer who cancelled.
  cancelled_at: When they cancelled, as text.
*/
SELECT
  'C-' || lpad(CAST(n AS VARCHAR), 4, '0') AS customer_id,
  CAST(TIMESTAMP '2026-04-02 09:00:00' + INTERVAL (n % 28) DAY AS VARCHAR) AS cancelled_at
FROM range(1, 2001) AS customers(n)
WHERE n * 37 % 100 < 30
