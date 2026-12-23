/* lakana
description: Each cancelled subscription, typed.
kind: fact
grain: One row per customer and cancellation.
key: [customer_id, cancelled_at]
time: cancelled_at
*/
SELECT customer_id, CAST(cancelled_at AS TIMESTAMP) AS cancelled_at
FROM bronze.cancellations
