# Declare a table's model

A table's model says what the table is and how it relates to others: its `kind` (a `fact`, a
`dimension`, a `wide` table for consumption, or a `staging` step), its `grain` (one sentence on what
exactly one row stands for), its `key` (the columns that identify a row) and its `references` (for
a column, the table its values point at). You write it in the header of the asset that builds the
table. People read it in `lakana table show` and find tables by it; the platform turns the key and
each reference into checks that run after every build, and builds a referenced table first. This
page builds a small star, one fact and two dimensions, and walks through what each part does.

## Write the headers

Each dimension declares its key. A dimension needs one, because a fact refers to it by that key:

<!-- source: docs/examples/see-a-tables-model/project/assets/gold/dim_store.sql -->
```sql
/* lakana
description: The stores.
kind: dimension
grain: One row per store.
key: store_id
*/
SELECT store_id, name FROM bronze.stores
```

<!-- source: docs/examples/see-a-tables-model/project/assets/gold/dim_product.sql -->
```sql
/* lakana
description: The products.
kind: dimension
grain: One row per product.
key: sku
*/
SELECT sku, name FROM bronze.products
```

The fact declares its grain, its key, and the dimension each of its `store_id` and `sku` points
at. `checks: references: warn` makes a missing product or store a warning instead of a failure, so
the table is still published while you clear up the data:

<!-- source: docs/examples/see-a-tables-model/project/assets/gold/fact_sales.sql -->
```sql
/* lakana
description: Sales per store, product and day.
kind: fact
grain: One row per store, product and calendar day.
key: [date, store_id, sku]
references:
  store_id: gold.dim_store
  sku: gold.dim_product
checks:
  references: warn
*/
SELECT date, store_id, sku, SUM(amount) AS amount
FROM bronze.sales
GROUP BY date, store_id, sku
```

`store_id: gold.dim_store` is the short form: it points at the target's single key column. To
point at another column, write it out (`sku: gold.dim_product.sku`). The rules for each field and
each kind are in
[Model fields](../reference/asset-front-matter.md#model-fields-kind-grain-key-and-references).

A project can require a kind per layer, such as `staging` in silver and `fact`, `dimension`, `wide` or
`feature` in gold: see [Keep layers apart](keep-layers-apart.md).

A dimension whose rows change can keep every version with `write: history`; a fact then points at
the version valid at its own time with `customer_id: {to: gold.dim_customer, at: ordered_at}`. See
[Keeping the history of a dimension](../reference/history.md).

### A feature table

A feature table (`kind: feature`) holds the values a model learns from, in gold. Its `key:` names
the entity each value is about, and `time:` the moment from which the row's values were known.
Here each day's revenue is known at the midnight after the day:

<!-- source: docs/examples/features/project/assets/gold/customer_revenue.sql -->
```sql
/* lakana
description: Each customer's revenue per day, known once the day is over.
kind: feature
grain: One row per customer and day.
key: customer_id
time: event_time
columns:
  event_time: When the day's revenue was known, the midnight after the day it counts.
*/
SELECT
  customer_id,
  CAST(ordered_at + INTERVAL 1 DAY AS TIMESTAMP) AS event_time,
  SUM(amount) AS revenue
FROM silver.orders
GROUP BY customer_id, ordered_at
```

The time is never part of `key:`, and `key: none` is refused. Instead of `time:`, a feature table
can keep its history with `write: history`: its versions' `valid_from` and `valid_to` are then the
time. `write: merge` is refused for a feature table with `time:`, because a merge on the entity
alone would overwrite its earlier values. The generated `key_unique` and `key_not_null` checks
run over `key:` and `time:` together: one value per entity and time. Before they count, the
worker checks that the `time:` column is a date or a timestamp; a time read as text must be cast
in the asset (see
[Before a generated check counts](../reference/checks.md#before-a-generated-check-counts)).
The rules are in [Rules for each kind](../reference/asset-front-matter.md#rules-for-each-kind),
and the whole of it in [Feature tables](../reference/features.md).

## Deploy, and see the generated checks

<!-- source: docs/examples/see-a-tables-model/run.sh#deploy -->
```bash
lakana deploy --env dev
```

<!-- output: see-a-tables-model#deploy -->
```text
Queued deploy 998eb674-5380-4c98-bc5e-6adf7fa08289
Deployed shop in dev at a0cc65e071af8181cdbbf28fef82a4821f37912d
┏━━━━━━━━┳━━━━━━━━━━━━━━━━━━┓
┃ change ┃ table            ┃
┡━━━━━━━━╇━━━━━━━━━━━━━━━━━━┩
│ added  │ bronze.products  │
│ added  │ bronze.sales     │
│ added  │ bronze.stores    │
│ added  │ gold.dim_product │
│ added  │ gold.dim_store   │
│ added  │ gold.fact_sales  │
└────────┴──────────────────┘
Checks:
  gold.dim_product: key_not_null (generated), key_unique (generated)
  gold.dim_store: key_not_null (generated), key_unique (generated)
  gold.fact_sales: key_not_null (generated), key_unique (generated), ref_sku (generated) (warn), ref_store_id (generated) (warn)
Hint: run 'lakana run --env dev' to run what you just deployed.
```

No file under `checks/` was written. Each `key:` became two checks, `key_unique` (no two rows share
a key) and `key_not_null` (no key column is null), and each reference became `ref_<column>` (every
non-null value exists in the target's key). `(warn)` marks the checks that only warn; the others
block, as a hand-written check does by default. What each check returns is in
[Generated checks](../reference/checks.md#generated-checks).

## Run, and read a reference check that warns

One sale in `bronze.sales` is of the product `soup`, which `gold.dim_product` does not list.

<!-- source: docs/examples/see-a-tables-model/run.sh#run -->
```bash
lakana run --env dev
```

The run succeeds, because the reference checks only warn. Its summary, and its checks in name
order, are in `lakana runs show`:

<!-- source: docs/examples/see-a-tables-model/run.sh#show -->
```bash
lakana runs show "$RUN_ID" --env dev
```

<!-- output: see-a-tables-model#show -->
```text
┌─────────────────────┬──────────────────────────────────────────┐
│ id                  │ ebf30d83-682e-4440-bdbc-0e746209e52c     │
│ repository          │ shop                                     │
│ commit_sha          │ 82ed7196cd20852da62c39842143b603889547a7 │
│ kind                │ full                                     │
│ job                 │                                          │
│ trigger             │                                          │
│ scheduled_for       │                                          │
│ missed              │ 0                                        │
│ status              │ succeeded                                │
│ cancel_requested    │ False                                    │
│ triggered_by        │ admin                                    │
│ run_as              │ admin                                    │
│ resumed_from_run_id │                                          │
│ error_message       │                                          │
│ created_at          │ 2026-10-29T20:20:36.264575+00:00         │
│ started_at          │ 2026-10-29T20:20:36+00:00                │
│ finished_at         │ 2026-10-29T20:20:41+00:00                │
└─────────────────────┴──────────────────────────────────────────┘
┏━━━━━━━━━━━━━━━━━━┳━━━━━━━━━━━┳━━━━━━━━━┳━━━━━━┳━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━┓
┃ asset            ┃ status    ┃ attempt ┃ rows ┃ error                                    ┃
┡━━━━━━━━━━━━━━━━━━╇━━━━━━━━━━━╇━━━━━━━━━╇━━━━━━╇━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━┩
│ bronze.products  │ succeeded │ 1/3     │ 2    │                                          │
│ bronze.sales     │ succeeded │ 1/3     │ 4    │                                          │
│ bronze.stores    │ succeeded │ 1/3     │ 2    │                                          │
│ gold.dim_product │ succeeded │ 1/3     │ 2    │                                          │
│ gold.dim_store   │ succeeded │ 1/3     │ 2    │                                          │
│ gold.fact_sales  │ succeeded │ 1/3     │ 4    │ note: 1 check warned: `ref_sku` (1 row). │
└──────────────────┴───────────┴─────────┴──────┴──────────────────────────────────────────┘
Not shown: duration. Use --output json to see it.

Resources used (peak memory, processor time, bytes read):
  bronze.products attempt 1: 114 MiB · 0.3 s CPU · 0 B read
  bronze.sales attempt 1: 152 MiB · 0.5 s CPU · 0 B read
  bronze.stores attempt 1: 114 MiB · 0.3 s CPU · 0 B read
  gold.dim_product attempt 1: 115 MiB · 0.3 s CPU · 1.1 KiB read
  gold.dim_store attempt 1: 115 MiB · 0.3 s CPU · 1.1 KiB read
  gold.fact_sales attempt 1: 117 MiB · 0.3 s CPU · 2.0 KiB read

gold.dim_product           passed   2 of 2 checks passed
  key_not_null (generated) passed
  key_unique (generated)   passed
gold.dim_store             passed   2 of 2 checks passed
  key_not_null (generated) passed
  key_unique (generated)   passed
gold.fact_sales            warned   4 of 4 checks passed
  key_not_null (generated) passed
  key_unique (generated)   passed
  ref_sku (generated)      warned   1 row
  ref_store_id (generated) passed
```

A check that warns counts as passed, and its outcome is `warned`. `lakana check list` shows the
newest results of a table's checks, with the same `(generated)` mark:

<!-- source: docs/examples/see-a-tables-model/run.sh#check-list -->
```bash
lakana check list --env dev --table gold.fact_sales
```

The rows the check found are the sales whose product is missing:

<!-- source: docs/examples/see-a-tables-model/run.sh#check-rows -->
```bash
lakana check rows "$RUN_ID" gold.fact_sales/ref_sku --env dev
```

<!-- output: see-a-tables-model#check-rows -->
```text
┏━━━━━━━━━━━━┳━━━━━━━━━━┳━━━━━━┳━━━━━━━━┓
┃ date       ┃ store_id ┃ sku  ┃ amount ┃
┡━━━━━━━━━━━━╇━━━━━━━━━━╇━━━━━━╇━━━━━━━━┩
│ 2026-10-02 │ 2        │ soup │ 40.0   │
└────────────┴──────────┴──────┴────────┘
1 rows
```

The fix is in the data: list the product in `bronze.products`, commit, deploy and run again.

<!-- source: docs/examples/see-a-tables-model/fixed/assets/bronze/products.sql -->
```sql
/* lakana
description: Three products, written by hand.
*/
SELECT 'tea' AS sku, 'Green tea' AS name
UNION ALL SELECT 'cake', 'Carrot cake'
UNION ALL SELECT 'soup', 'Tomato soup'
```

<!-- source: docs/examples/see-a-tables-model/run.sh#run-fixed -->
```bash
lakana run --env dev
```

Now every check of the three tables passes.

## See the model, and find tables by it

`lakana table show` shows the model after the columns, with the newest result of each generated
check; [See a table's model](describe-a-table.md#see-a-tables-model) shows the block and explains
each line.

<!-- source: docs/examples/see-a-tables-model/run.sh#get -->
```bash
lakana table show gold.fact_sales --env dev
```

`lakana table references` shows the references in both directions: what a table points at, and
which tables point at it. The table page's References tab shows the same (see
[Open a table](open-a-table.md#references)).

<!-- source: docs/examples/see-a-tables-model/run.sh#references -->
```bash
lakana table references gold.dim_store --env dev
```

<!-- output: see-a-tables-model#references -->
```text
References: none.
Referenced by:
┏━━━━━━━━━━━━━━━━━┳━━━━━━━━━━┳━━━━━━━━━━━━━━━┓
┃ table           ┃ column   ┃ target_column ┃
┡━━━━━━━━━━━━━━━━━╇━━━━━━━━━━╇━━━━━━━━━━━━━━━┩
│ gold.fact_sales │ store_id │ store_id      │
└─────────────────┴──────────┴───────────────┘
```

Search finds a table by the words of its grain. The kind is not matched as text: to keep only the
tables of one kind, add `--model-kind` (`fact`, `dimension`, `wide`, `staging` or `feature`):

<!-- source: docs/examples/see-a-tables-model/run.sh#search -->
```bash
lakana search "calendar" --model-kind fact --env dev
```

<!-- output: see-a-tables-model#search -->
```text
┏━━━━━━━┳━━━━━━━━━━━━━━━━━━━━━━━━┳━━━━━━━━━┳━━━━━━━┳━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━┓
┃ kind  ┃ name                   ┃ matched ┃ where ┃ snippet                                      ┃
┡━━━━━━━╇━━━━━━━━━━━━━━━━━━━━━━━━╇━━━━━━━━━╇━━━━━━━╇━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━┩
│ table │ gold.fact_sales [fact] │ grain   │ table │ One row per store, product and calendar day. │
└───────┴────────────────────────┴─────────┴───────┴──────────────────────────────────────────────┘
```

`lakana table list NAMESPACE` takes `--model-kind` too. The search rules are in
[Search](../reference/search.md).

## Declare the measures

A fact's numbers are its measures. Say for each one how it is aggregated and what its numbers
are, so that people and agents add up the right columns the right way. A measure is metadata:
Lakana computes nothing from it, and a metric that spans tables or days still belongs in a SQL
asset.

<!-- source: docs/examples/see-a-tables-model/measures/assets/gold/fact_sales.sql -->
```sql
/* lakana
description: Sales per store, product and day.
kind: fact
grain: One row per store, product and calendar day.
key: [date, store_id, sku]
references:
  store_id: gold.dim_store
  sku: gold.dim_product
checks:
  references: warn
measures:
  amount:
    aggregation: sum
    currency: EUR
    label: Sales amount
    description: What the store took for the product that day.
*/
SELECT date, store_id, sku, SUM(amount) AS amount
FROM bronze.sales
GROUP BY date, store_id, sku
```

`amount` is summed over every dimension (`additive`, which `sum` implies) and is in euros. A
balance or a stock level that may be summed across stores but not across days says
`additivity: semi` and `not_over: date`; a price says `aggregation: avg` and is never summed.
Every rule is in [Measures](../reference/asset-front-matter.md#measures).

After a deploy and a run, `lakana table show` lists the measures under the model, and the
generated check `measures` has checked that `amount` is a number (a `decimal(38,1)` column), as
`sum` needs:

<!-- source: docs/examples/see-a-tables-model/run.sh#measures -->
```bash
lakana table show gold.fact_sales --env dev
```

<!-- output: see-a-tables-model#measures -->
```text
┌───────────────────┬──────────────────────────────────────────────────────────────────────────────┐
│ name              │ fact_sales                                                                   │
│ namespace         │ gold                                                                         │
│ kind              │ TABLE                                                                        │
│ state             │ published                                                                    │
│ uuid              │ 1d93cd3c-a835-47f2-9416-98d2913ef53d                                         │
│ metadata_location │ file:///home/you/.local/share/lakana/local/lake/dev/managed/gold/fact_sales… │
└───────────────────┴──────────────────────────────────────────────────────────────────────────────┘
Defined in: shop/assets/gold/fact_sales.sql
Description (from the project): Sales per store, product and day.
┏━━━━━━━━━━┳━━━━━━━━━━━━━━━┳━━━━━━━━━━┳━━━━━━━━━━━━━┳━━━━━━━━━━━━━━━━━━━━┓
┃ name     ┃ type          ┃ nullable ┃ description ┃ description_source ┃
┡━━━━━━━━━━╇━━━━━━━━━━━━━━━╇━━━━━━━━━━╇━━━━━━━━━━━━━╇━━━━━━━━━━━━━━━━━━━━┩
│ date     │ date          │ True     │             │                    │
│ store_id │ int           │ True     │             │                    │
│ sku      │ string        │ True     │             │                    │
│ amount   │ decimal(38,1) │ True     │             │                    │
└──────────┴───────────────┴──────────┴─────────────┴────────────────────┘
Model: fact
Grain: One row per store, product and calendar day.
Key: date, store_id, sku
  sku → gold.dim_product.sku (exists)
  store_id → gold.dim_store.store_id (exists)
Measures:
  amount: sum, additive, EUR — Sales amount
┏━━━━━━━━━━━━━━━━━━━━━━━━━━┳━━━━━━━━┳━━━━━━━━━━━━━━┳━━━━━━━━━━━━━━━━━━━━━━━━━━━┓
┃ check                    ┃ state  ┃ failing_rows ┃ finished_at               ┃
┡━━━━━━━━━━━━━━━━━━━━━━━━━━╇━━━━━━━━╇━━━━━━━━━━━━━━╇━━━━━━━━━━━━━━━━━━━━━━━━━━━┩
│ key_not_null (generated) │ passed │ 0            │ 2026-10-30T16:03:58+00:00 │
│ key_unique (generated)   │ passed │ 0            │ 2026-10-30T16:03:58+00:00 │
│ measures (generated)     │ passed │ 0            │ 2026-10-30T16:03:58+00:00 │
│ ref_sku (generated)      │ passed │ 0            │ 2026-10-30T16:03:58+00:00 │
│ ref_store_id (generated) │ passed │ 0            │ 2026-10-30T16:03:58+00:00 │
└──────────────────────────┴────────┴──────────────┴───────────────────────────┘
```

Search finds the column by its measure's label or description, `matched` `measure`.

## A reference sets the run order

A table the project builds and another table references is built first, as if the referencing
table read it. So selecting the fact with `--upstream` builds the two dimensions too. When a
dimension fails, or a blocking check sets it back, the fact is not built: here `bronze.products`
lists the product `soup` twice, `gold.dim_product`'s `key_unique` fails and blocks, and
`gold.fact_sales` ends `upstream_failed`.

<!-- source: docs/examples/see-a-tables-model/run.sh#upstream -->
```bash
lakana run --env dev --select gold.fact_sales --upstream
```

This holds whatever `checks: references:` says: `warn` lets the fact be published with a missing
key, but not built after a dimension that failed. Two tables that reference each other are a cycle,
and the deploy refuses it. The details are in
[A reference sets the run order](../reference/checks.md#a-reference-sets-the-run-order).

## When a generated check errors

A deploy does not know the types of the columns, nor the columns of a `SELECT *` or a Python asset.
So before a generated check counts, the worker compares the columns and types of the table it
wrote. A problem makes the check `errored`, and a blocking check that errored sets the table back
like a failed one. The message says which of these it is:

| The message starts with | It means | What to do |
|---|---|---|
| ``Key column `…` is not a column of …`` | The table has no such column (a column that differs only in letter case is named) | Fix `key:` or the `SELECT`, and deploy again. |
| ``Key column `…` is double, a floating-point type`` | A float or double cannot identify a row | Cast the column in the asset, for example to `DECIMAL`, `BIGINT` or `VARCHAR`. |
| ``Reference column `…` is not a column of …`` | The table has no such column | Fix `references:` or the `SELECT`, and deploy again. |
| ``The reference `…` … cannot be checked`` | The target is gone, the run's principal may not read it, or it no longer has the key column; the message does not say which | Check the target and its column, and grant the run's principal `READ_TABLE` on it. |
| ``The reference `…` … has a type that differs`` | The column and the target's key column have different types (only `int` and `long` match each other) | Cast the column to the type `lakana table show` shows for the target's column. |

The full texts are in
[Before a generated check counts](../reference/checks.md#before-a-generated-check-counts).

## When a deploy refuses

The model is checked at every deploy, and a header that breaks a rule stops the deploy with the
file and line; nothing changes in the environment. Here `gold.dim_product` was given `key: none`:

<!-- source: docs/examples/see-a-tables-model/run.sh#refused -->
```bash
lakana deploy --env dev
```

<!-- output: see-a-tables-model#refused -->
```text
Queued deploy 64d1c3e0-9900-44d7-8b1a-89a352c8f6ee
Error: assets/gold/dim_product.sql:1: Asset `gold.dim_product` is a dimension and needs `key:`;
`key: none` is not allowed for a dimension, because nothing could refer to it.
```

Put the key back, commit and deploy. The other messages, for a missing grain or key, a reference
whose target does not exist or that you may not read, a target without a key, or a reference to a
`staging` table, are in
[Model fields](../reference/asset-front-matter.md#model-fields-kind-grain-key-and-references).

## What a reader sees

Everyone who may read a table sees its model. A reference to a table the reader may not read is
not listed: `lakana table show` says how many there are (`1 more reference to a table you cannot
read`), `lakana table references` says the same of the tables that reference this one (`3 more from
tables you cannot read`), and a hidden reference never says whether its target exists. The
`ref_<column>` check of such a reference is left out of every listing of checks, which say instead
how many were left out (`1 check of a reference to a table you cannot read is not shown.`), and of
a task's message, so such a reader is not shown ``note: 1 check warned: `ref_sku` (1 row).``;
search never shows the grain or kind of a table the reader may not read. Key checks and
hand-written checks are shown as always. The details are in
[See a table's model](describe-a-table.md#see-a-tables-model).
