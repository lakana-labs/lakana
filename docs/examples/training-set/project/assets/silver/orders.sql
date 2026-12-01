/* lakana
description: The orders as the shop shows them.
*/
SELECT * FROM (
  VALUES
    (1, 'C-1', DATE '2026-01-01', 10.00),
    (2, 'C-1', DATE '2026-01-10', 20.00),
    (3, 'C-1', DATE '2026-02-11', 30.00)
) AS shop(order_id, customer_id, ordered_at, amount)
