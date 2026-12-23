/* lakana
description: The customers the churn model never learned from, on 1 March 2026, and whether each churned.
kind: fact
grain: One row per customer and moment.
key: [customer_id, as_of]
time: as_of
columns:
  churned: Whether the customer placed no order in the 30 days from `as_of`; the label.
*/
SELECT customer_id, as_of, churned
FROM gold.churn_spine
WHERE customer_id LIKE '%0' AND as_of = DATE '2026-03-01'
