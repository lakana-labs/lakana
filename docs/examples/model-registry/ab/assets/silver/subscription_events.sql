/* lakana
description: Each cancellation or pause of a subscription, typed.
kind: fact
grain: One row per customer and event.
key: [customer_id, event_time]
time: event_time
*/
SELECT
  customer_id,
  lower(event) AS event,
  CAST(event_time AS TIMESTAMP) AS event_time
FROM bronze.subscription_events
