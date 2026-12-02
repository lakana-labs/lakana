/* lakana
description: The customers and moments the churn model learns from, and whether each churned.
kind: fact
grain: One row per customer and moment.
key: [customer_id, as_of]
time: as_of
columns:
  churned: Whether the customer stopped ordering in the 30 days after `as_of`; the label.
*/
SELECT * FROM (
  VALUES
    ('C-1', DATE '2026-01-10', false),
    ('C-1', DATE '2026-02-10', false),
    ('C-2', DATE '2026-01-10', true)
) AS moments(customer_id, as_of, churned)
