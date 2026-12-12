/* lakana
description: The customers of January's retention offer, on the day the offer goes out.
kind: fact
grain: One row per customer and offer day.
key: [customer_id, as_of]
time: as_of
*/
SELECT
  customer_id,
  DATE '2026-01-15' AS as_of
FROM silver.customers
