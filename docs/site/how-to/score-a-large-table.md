# Score a large table in batches

A Python asset gets each input as one `polars.DataFrame` and returns one: simple, and right while
the table fits in the task's memory. When it does not, a churn model that scores every customer
for example, read the table in batches and yield the result in batches: memory then holds one
batch at a time, and Lakana still writes the whole result as one new version of the table. Use
it only when you need it; whole inputs stay the simpler path.

The shortest path is two changes to an asset: wrap the input in `lakana.batched(...)`, and
`yield` a DataFrame per batch instead of returning one. The example on this page is in
`docs/examples/batched-scoring`, and is tested. Its table is small, as every example's is; the
code is the same for a table of millions of rows.

## Read the input in batches

`lakana.batched("silver.customers", rows=1_000)` hands the function the table 1,000 rows at a
time (100,000 when `rows=` is left out). Its parameter is not a DataFrame but something to loop
over: each turn of the loop fetches the next batch from the server. A model's asset can learn
from a large table this way, adding up what it needs batch by batch, and store the model as an
artifact:

<!-- source: docs/examples/batched-scoring/project/assets/gold/churn_model.py -->
```python
"""A small churn model: each segment's average monthly spend, learnt one batch at a time."""

import json
from pathlib import Path

import polars as pl

import lakana
from lakana import asset


@asset(
    inputs={"customers": lakana.batched("silver.customers", rows=1_000)},
    output="artifact",
)
def churn_model(customers) -> Path:
    """Add up each segment's spend batch by batch; store the averages as the model."""
    spend: dict[int, float] = {}
    counted: dict[int, int] = {}
    for batch in customers:
        totals = batch.group_by("segment").agg(
            pl.col("monthly_spend").sum().alias("spend"), pl.len().alias("customers")
        )
        for segment, total, number in totals.iter_rows():
            spend[segment] = spend.get(segment, 0.0) + total
            counted[segment] = counted.get(segment, 0) + number
    averages = {str(segment): spend[segment] / counted[segment] for segment in spend}
    path = lakana.output_dir() / "model.json"
    path.write_text(json.dumps(averages))
    return path
```

## Yield the result in batches

A function that `yield`s DataFrames writes its table in batches. Each batch goes to the server
as it comes; when the function ends, Lakana writes all of them as one new version of the table.
If the run fails at any batch, the table stays as it was. The scoring asset reads the customers in
batches and the model whole:

<!-- source: docs/examples/batched-scoring/project/assets/gold/churn_scores.py -->
```python
"""The churn risk of every customer, scored one batch at a time."""

import json
from pathlib import Path

import polars as pl

import lakana
from lakana import asset


@asset(
    inputs={
        "customers": lakana.batched("silver.customers", rows=1_000),
        "model": "gold.churn_model",
    }
)
def churn_scores(customers, model: Path):
    """Compare each customer's spend with their segment's average; yield one batch at a time."""
    averages = {int(segment): value for segment, value in json.loads(model.read_text()).items()}
    for batch in customers:
        print(f"scoring {batch.height} customers")
        average = pl.col("segment").replace_strict(averages, return_dtype=pl.Float64)
        yield batch.select(
            "customer_id",
            churn_risk=(1 - pl.col("monthly_spend") / average).clip(0, 1),
        )
```

Every batch must have the same columns, in the same order and with the same types, as the first.
A function that yields writes by replace (the default) or by append; a merge or a history write
needs every row at once and is refused when you deploy.

## Deploy, run and read the scores

Commit the files, then deploy and run as for any project:

<!-- source: docs/examples/batched-scoring/run.sh#deploy -->
```bash
lakana repo add shop --kind local --url "$PWD"
lakana deploy --env dev
```

<!-- source: docs/examples/batched-scoring/run.sh#run -->
```bash
lakana run --env dev
```

The run's log says how many customers each batch held (`lakana runs logs`). Read the scores:

<!-- source: docs/examples/batched-scoring/run.sh#query -->
```bash
lakana sql "SELECT * FROM gold.churn_scores ORDER BY customer_id LIMIT 3" --env dev
```

<!-- output: batched-scoring#query -->
```text
┏━━━━━━━━━━━━━┳━━━━━━━━━━━━━━━━━━━━┓
┃ customer_id ┃ churn_risk         ┃
┡━━━━━━━━━━━━━╇━━━━━━━━━━━━━━━━━━━━┩
│ 0           │ 1.0                │
│ 1           │ 0.9260739260739261 │
│ 2           │ 0.8524426719840477 │
└─────────────┴────────────────────┘
3 rows
```

## When it does not work

- **The deploy refuses the asset.** A batched input is written as a literal, one input at most
  is batched, an artifact cannot be, and a function that yields cannot merge, keep history,
  write an artifact or declare connections. Each refusal says what to change;
  [Batches](../reference/python-assets.md#batches) lists them.
- **`batch 1 has other columns than batch 0`.** One batch has a column more, less or of another
  type than the first. Select the same columns, with the same types, in every batch.
- **`input 'customers' arrives in batches and can be read once`.** The function loops over the
  input twice. Keep what you need from each batch in the first loop, or read the input whole.
- **The task still runs out of memory.** Lower `rows=`, and keep nothing from earlier batches
  that grows with the table.

[Batches](../reference/python-assets.md#batches) has every rule, limit and message. A training
set can be read in batches too: wrap it, `lakana.batched(lakana.training_set(...))`
([Training sets](../reference/features.md#training-sets)).
