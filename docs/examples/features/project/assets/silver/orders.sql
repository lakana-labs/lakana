/* lakana
description: The orders as the shop shows them.
*/
SELECT * FROM (
  VALUES
    (1, 'C-001', DATE '2026-01-10', 40.00),
    (2, 'C-001', DATE '2026-01-12', 80.00),
    (3, 'C-002', DATE '2026-01-15', 30.00)
) AS shop(order_id, customer_id, ordered_at, amount)
