/* lakana
description: What each customer did when January's subscription came up for renewal, as the billing system sends it.
columns:
  customer_id: The customer.
  event: CANCELLED or RENEWED, in capitals.
  event_time: When it happened, as text.
*/
SELECT
  'C-' || lpad(CAST(n AS VARCHAR), 4, '0') AS customer_id,
  CASE WHEN n * 37 % 700 < 240 AND n * 11 % 13 < 5 OR n % 9 = 0 THEN 'CANCELLED' ELSE 'RENEWED' END AS event,
  CAST(
    CASE
      WHEN n * 37 % 700 < 240 AND n * 11 % 13 < 5 OR n % 9 = 0
        THEN TIMESTAMP '2026-01-15 00:00:00' + INTERVAL (n % 29 + 1) DAY
      ELSE TIMESTAMP '2026-02-14 00:00:00'
    END AS VARCHAR
  ) AS event_time
FROM range(1, 2001) AS numbers(n)
