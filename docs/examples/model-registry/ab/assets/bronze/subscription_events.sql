/* lakana
description: The cancellations and pauses of January's subscriptions, as the billing system sends them; a customer who simply renewed has no row.
columns:
  customer_id: The customer.
  event: CANCELLED or PAUSED, in capitals.
  event_time: When it happened, as text.
*/
SELECT
  'C-' || lpad(CAST(n AS VARCHAR), 4, '0') AS customer_id,
  CASE WHEN n * 37 % 700 < 240 AND n * 11 % 13 < 5 OR n % 9 = 0 THEN 'CANCELLED' ELSE 'PAUSED' END AS event,
  CAST(TIMESTAMP '2026-01-15 12:00:00' + INTERVAL (n % 29) DAY AS VARCHAR) AS event_time
FROM range(1, 2001) AS numbers(n)
WHERE n * 37 % 700 < 240 AND n * 11 % 13 < 5 OR n % 9 = 0 OR n % 11 = 0
