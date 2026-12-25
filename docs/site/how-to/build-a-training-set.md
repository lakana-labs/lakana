# Build a training set

A model that learns from today's values of its features learns from the future: a customer's
revenue of next month says a lot about whether they churned this month. A training set gives each
row of your training data the feature values that were known at that row's moment, and none from
later. You declare it in a Python asset; Lakana joins the tables "as of" each row's time when the
task runs, as the run's principal, with its grants, row filters and column masks.

The shortest path is three files: a feature table, a spine and the asset that declares the
training set. The example on this page is in `docs/examples/training-set`, and is tested.

## Declare a feature table

A feature table says which entity each value is about (`key:`) and from when it is known
(`time:`). Here, each customer's revenue per day, read from the orders in silver. A row's time is
the moment its value was known, not the day it counts: a day's revenue is complete only when the
day is over, so it is stamped with the midnight after it:

<!-- source: docs/examples/training-set/project/assets/gold/customer_revenue.sql -->
```sql
/* lakana
description: Each customer's revenue per day, known once the day is over.
kind: feature
grain: One row per customer and day.
key: customer_id
time: known_at
columns:
  known_at: When the day's revenue was known, the midnight after the day it counts.
*/
SELECT
  customer_id,
  CAST(ordered_at + INTERVAL 1 DAY AS TIMESTAMP) AS known_at,
  SUM(amount) AS revenue
FROM silver.orders
GROUP BY customer_id, ordered_at
```

Stamped with its own day instead (a date is midnight at the start of the day), the revenue would
be seen from the first moment of that day, before the day's later orders were placed: the model
would learn from the future.

[Feature tables](../reference/features.md) has the rules, and a feature table that keeps the
history of its values.

## Declare a spine

The spine holds the rows the model learns from: an entity, a moment and, usually, the label. It
has a column of the same name as each feature table's key, and a time column, here given by its
`time:`:

<!-- source: docs/examples/training-set/project/assets/gold/churn_spine.sql -->
```sql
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
```

## Declare the training set

A Python asset names the training set as one of its inputs, with `lakana.training_set`. Its
parameter gets one `polars.DataFrame`: every column of the spine, then the feature tables'
columns. This asset writes the frame as it gets it, to show what a model would learn from; a
model's asset trains on it instead.

<!-- source: docs/examples/training-set/project/assets/gold/churn_training_frame.py -->
```python
"""The frame a churn model trains on: each moment of the spine with what was known then."""

import polars as pl

import lakana
from lakana import asset


@asset(
    inputs={
        "train": lakana.training_set(spine="gold.churn_spine", features=["gold.customer_revenue"])
    }
)
def churn_training_frame(train: pl.DataFrame) -> pl.DataFrame:
    """Write the training set as it arrives, to show what a model would learn from."""
    return train
```

A whole feature table gives every column but its key and its time. To take some columns only,
name them: `features=["gold.customer_revenue.revenue"]`. When the spine's time column is not its
`time:`, name it with `time="as_of"`.

## Deploy, run and read the frame

Commit the files, then deploy and run as for any project. The deploy checks the training set: the
tables exist and you may read them, each feature table is one, the spine has their key columns,
and no column comes from two of them.

<!-- source: docs/examples/training-set/run.sh#deploy -->
```bash
lakana repo create shop --kind local --url "$PWD"
lakana deploy --env dev
```

<!-- source: docs/examples/training-set/run.sh#run -->
```bash
lakana run --env dev
```

<!-- source: docs/examples/training-set/run.sh#query -->
```bash
lakana sql "SELECT * FROM gold.churn_training_frame ORDER BY ALL" --env dev
```

<!-- output: training-set#query -->
```text
┏━━━━━━━━━━━━━┳━━━━━━━━━━━━┳━━━━━━━━━┳━━━━━━━━━┓
┃ customer_id ┃ as_of      ┃ churned ┃ revenue ┃
┡━━━━━━━━━━━━━╇━━━━━━━━━━━━╇━━━━━━━━━╇━━━━━━━━━┩
│ C-1         │ 2026-01-10 │ False   │ 20.0    │
│ C-1         │ 2026-02-10 │ False   │ 20.0    │
│ C-2         │ 2026-01-10 │ True    │         │
└─────────────┴────────────┴─────────┴─────────┘
3 rows
```

The orders of `C-1` are on 1 January (10.00), 9 January (20.00) and 10 February (30.00); each
day's revenue is known at the midnight after it. At 10 January (midnight, the start of the day)
the frame holds 20.00, known at exactly that moment: a value known at the spine's time is seen.
At 10 February it still holds 20.00: the revenue of that day is known only at its end. `C-2` has
no order and keeps its row, with no revenue. The frame's lineage names the spine and the feature
table as its sources.

## When it does not work

- **The deploy refuses the training set.** Each refusal names the training set and what to
  change;
  [What the deploy refuses in a training set](../reference/features.md#what-the-deploy-refuses-in-a-training-set)
  lists them.
- **The run fails with `Resolving the tables this query reads failed (PermissionDenied).`** The
  task's failure code is `permission_denied`. The
  run's principal may not read one of the tables, and the text does not say which. Check that
  each table is named in the training set, and that the run's principal has `READ_TABLE` on the
  spine and on every feature table; an administrator of the environment grants it.
- **The training set is too large.** It is read whole into the task's memory. Use a smaller
  spine (fewer rows or a narrower time range), or fewer features or columns.
- **A history feature table whose key checks run in `warn`.** Its versions could overlap and add
  rows to the training set, so the deploy refuses it, also when `warn` comes from the project's
  `checks.on_failure`: set `checks: key: block` for the table.
- **Masks on a key or a time.** The join runs on the values the run's principal sees; a mask on
  a key or time column of the spine or a feature table changes which rows match.

[Training sets](../reference/features.md#training-sets) has every rule, limit and message.
