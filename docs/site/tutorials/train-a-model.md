# Train a model and score with it

At the end of this tutorial you will have a model that predicts which customers of a shop are
about to stop ordering, trained on features that Lakana built from your own tables, and a table in
gold that a schedule fills with every customer's score. You will know what the model learned from,
who may read what, and how a prediction leads back to the data behind it.

You build it in the order a team would:

1. **Data in silver.** Customers with their plans, and their orders.
2. **A fact and a dimension in gold.** Every order, and every version of every customer's plan.
3. **Feature tables.** What was known about each customer, and from when: how much they ordered
   lately, and what their plan costs.
4. **A training set.** For two moments in the past, each customer, what was known about them then,
   and whether they ordered again: the rows a model learns from.
5. **A model.** Trained by hand, stored with what it learned from, and named the **champion**.
6. **Scores on a schedule.** A job that scores every customer with the champion every minute.
7. **Who sees what** and **where predictions come from**: an analyst who reads the scores and not
   the model, and the lineage from a score back to the model's training data.

You need what "Getting started" gave you: a Lakana installed on your machine, `git` set up with
your name, and [`uv`](https://docs.astral.sh/uv/) on your path. You should know some SQL and a
little Python. Plan on thirty minutes. The first Python run is slower than the next ones, because
Lakana prepares a Python environment for your project and downloads scikit-learn, skops and the
packages they need, about 80 MB.

## Start a local instance

If the instance from [Getting started](getting-started.md) is still running, skip this section.
If not, start one in a terminal and leave that terminal open. Use a second terminal for everything
below. "Getting started" explains what you will see.

<!-- source: docs/examples/getting-started/start.sh#start -->
```bash
lakana server start --local
```

## Start a project

Create a new project named `churn`. The option `--no-sample` leaves out the sample that
`lakana init` writes, so the project holds only what you write:

<!-- source: docs/examples/predict-churn/run.sh#init -->
```bash
cd ~
lakana init churn --no-sample
cd churn
```

`lakana init` prints a list of next steps, as in "Getting started". This tutorial gives its own
steps, so you can ignore that list.

## Dependencies

The model and two other assets later in this tutorial are Python. A Python asset runs in its own
Python environment, which Lakana builds from the project's lock file, `uv.lock`. Open
`pyproject.toml`, which `lakana init` wrote, delete the line `dependencies = []`, and in the
comment block below it delete the `# ` at the start of the `dependencies` line. Then add the two
libraries the model needs. The file then reads (the comments are left out here):

<!-- source: docs/examples/predict-churn/project/pyproject.toml -->
```toml
[project]
name = "churn"
version = "0.1.0"
requires-python = ">=3.11"
dependencies = ["lakana[assets]==<version>", "scikit-learn>=1.5,<2", "skops>=0.10,<1"]

[dependency-groups]
dev = ["pytest>=8"]
```

`lakana[assets]` brings what a Python asset needs, among it `polars`, a library for tables. The
number after `==` is the version of your instance, shown here as `<version>`; keep the one
`lakana init` wrote. `scikit-learn` trains the model, and `skops` stores it in a format that runs
no code when it is loaded, unlike Python's `pickle`. The `dev` group is for your own tests and is
not installed for a task.

Create the lock file. It needs a network connection to the public package index:

<!-- source: docs/examples/predict-churn/run.sh#lock -->
```bash
uv lock
```

The path and the Python version on the first line are your own, and the number of packages
changes with the packages on the public index:

<!-- output: predict-churn#lock -->
```text
Using CPython 3.14.4 interpreter at: /home/you/lakana/.venv/bin/python3
Resolved 48 packages in 373ms
```

## The data in silver

An **asset** is one file that describes one table. Its place decides its name:
`assets/silver/customers.sql` becomes the table `silver.customers`. In a real project these tables
come from your source systems; here they are generated, so that you need no data file. Create
`assets/silver/customers.sql`. It holds 2,000 customers, each on one of three plans since
October 2025:

<!-- source: docs/examples/predict-churn/project/assets/silver/customers.sql -->
```sql
/* lakana
description: The shop's customers and their plans, as the CRM exports them; generated for the tutorial.
kind: dimension
grain: One row per customer.
key: customer_id
columns:
  plan: The customer's plan, basic, plus or pro.
  plan_since: The day the customer's current plan started.
*/
SELECT
  'C-' || lpad(CAST(n AS VARCHAR), 4, '0') AS customer_id,
  CASE n % 3 WHEN 0 THEN 'basic' WHEN 1 THEN 'plus' ELSE 'pro' END AS plan,
  DATE '2025-10-01' AS plan_since
FROM range(1, 2001) AS customers(n)
```

The comment at the top is the asset's documentation. `kind: dimension` says that the table
describes things (here customers) rather than events, and `key:` names the column that tells two
customers apart.

Create `assets/silver/orders.sql`, the orders from November 2025 to March 2026. Each customer has
one to five orders, spread over the months by fixed arithmetic, so that your numbers match this
page:

<!-- source: docs/examples/predict-churn/project/assets/silver/orders.sql -->
```sql
/* lakana
description: The shop's orders from November 2025 to March 2026; generated for the tutorial.
columns:
  ordered_at: The day the order was placed.
  amount: What the customer paid, in euros.
*/
SELECT
  n * 10 + slot AS order_id,
  'C-' || lpad(CAST(n AS VARCHAR), 4, '0') AS customer_id,
  DATE '2025-11-01' + CAST((n * 37 + slot * 29) % 151 AS INTEGER) AS ordered_at,
  CAST(20 + (n * 13 + slot * 7) % 80 AS DECIMAL(10, 2)) AS amount
FROM range(1, 2001) AS customers(n), range(0, 5) AS slots(slot)
WHERE slot <= (n + 3) % 7
```

## A fact and a dimension in gold

Gold holds the tables people and models use. A **fact** records events, one row per event; a
**dimension** describes the things the events are about. Together they are a star schema, as in
[Model a star schema](../how-to/model-a-star-schema.md).

Create `assets/gold/fact_orders.sql`. `time:` names the column that says when each order happened:

<!-- source: docs/examples/predict-churn/project/assets/gold/fact_orders.sql -->
```sql
/* lakana
description: Every order the shop took.
kind: fact
grain: One row per order.
key: order_id
time: ordered_at
*/
SELECT order_id, customer_id, ordered_at, amount FROM silver.orders
```

Create `assets/gold/dim_customer.sql`. A customer's plan changes, and a model that learns from
February must see the plan a customer had in February, not the one they have today. So the
dimension keeps every version of every customer's plan: `write: history` keeps the old version
when a value changes, and `valid_from: plan_since` takes the moment a new version starts from the
CRM's own column. [Keep the history of a dimension](../how-to/keep-the-history-of-a-dimension.md)
says more:

<!-- source: docs/examples/predict-churn/project/assets/gold/dim_customer.sql -->
```sql
/* lakana
description: Every version of every customer's plan, with what the plan costs a month.
kind: dimension
grain: One row per customer and version of their plan.
key: customer_id
write: history
valid_from: plan_since
columns:
  plan_price: What the plan costs a month, in euros.
*/
SELECT
  customer_id,
  plan,
  CASE plan WHEN 'basic' THEN 10 WHEN 'plus' THEN 20 ELSE 40 END AS plan_price,
  plan_since
FROM silver.customers
```

## Feature tables

A **feature** is a value a model learns from, such as a customer's revenue in the last 90 days. A
**feature table** (`kind: feature`) holds such values for an entity, here a customer (its `key:`),
and says from when each value was known (its time). That is what lets Lakana give a model, for a
moment in the past, only what was known at that moment. Feature tables are ordinary assets in
gold; they read silver and gold, never bronze.

Create `assets/gold/customer_activity.sql`. For the first of each month it counts each customer's
orders in the 90 days before, and what they came to. The time is `known_at`, the first of the
month: only then are the 90 days complete. It reads the fact:

<!-- source: docs/examples/predict-churn/project/assets/gold/customer_activity.sql -->
```sql
/* lakana
description: How much each customer ordered in the 90 days before the first of each month.
kind: feature
grain: One row per customer and month.
key: customer_id
time: known_at
columns:
  known_at: The first of the month, when the 90 days before it are complete.
  orders_90d: How many orders the customer placed in those 90 days.
  revenue_90d: What those orders came to, in euros.
*/
SELECT
  c.customer_id,
  m.known_at,
  CAST(count(o.order_id) AS DOUBLE) AS orders_90d,
  CAST(coalesce(sum(o.amount), 0) AS DOUBLE) AS revenue_90d
FROM (SELECT DISTINCT customer_id FROM gold.fact_orders) AS c
CROSS JOIN (
  VALUES (DATE '2026-01-01'), (DATE '2026-02-01'), (DATE '2026-03-01'), (DATE '2026-04-01')
) AS m(known_at)
LEFT JOIN gold.fact_orders AS o
  ON o.customer_id = c.customer_id
  AND o.ordered_at >= m.known_at - INTERVAL 90 DAY
  AND o.ordered_at < m.known_at
GROUP BY c.customer_id, m.known_at
```

Create `assets/gold/customer_plan.sql`, what each customer's plan costs a month. It reads the
dimension, and keeps history the same way: its versions' `valid_from` and `valid_to` are its time,
so it takes no `time:`. The `valid_from` of the dimension's version becomes the start of its own:

<!-- source: docs/examples/predict-churn/project/assets/gold/customer_plan.sql -->
```sql
/* lakana
description: What each customer's plan costs a month, with every earlier price kept.
kind: feature
grain: One row per customer and version of their plan.
key: customer_id
write: history
valid_from: plan_from
columns:
  plan_price: What the customer's plan costs a month, in euros.
*/
SELECT customer_id, CAST(plan_price AS DOUBLE) AS plan_price, valid_from AS plan_from
FROM gold.dim_customer
WHERE is_current
```

[Feature tables](../reference/features.md) lists every rule.

## Commit, deploy and run

Git needs to know who you are. Skip this block if `git commit` has worked on this machine before,
as it did if you finished "Getting started". If not, set your name and email once, with your own
values:

<!-- source: docs/examples/predict-churn/run.sh#git-identity -->
```bash
git config --global user.name "Your Name"
git config --global user.email "you@example.com"
```

Turn the folder into a git repository and commit everything, including `uv.lock`. A deploy reads a
commit, so a file that is not committed is not deployed:

<!-- source: docs/examples/predict-churn/run.sh#commit -->
```bash
git init
git add -A
git commit -m "Orders and customers, a fact and a dimension, and two feature tables"
```

Tell Lakana where the repository is, and deploy it to `dev`:

<!-- source: docs/examples/predict-churn/run.sh#deploy -->
```bash
lakana repo create churn --kind local --url "$PWD"
lakana deploy --env dev
```

The deploy lists the six tables as added, and the checks it generated from the headers: a key
must be unique and never empty, and each version of a history table gets a key of its own. The
identifier and the commit differ on your machine:

<!-- output: predict-churn#deploy -->
```text
Registered repository churn
Queued deploy 596c4ac9-56f3-4bda-a977-ddaf3ab90a7b
Deployed churn in dev at e7df2f8b5273db8b52dddc4d6c3e3e58b3e578e3
┏━━━━━━━━┳━━━━━━━━━━━━━━━━━━━━━━━━┓
┃ change ┃ table                  ┃
┡━━━━━━━━╇━━━━━━━━━━━━━━━━━━━━━━━━┩
│ added  │ gold.customer_activity │
│ added  │ gold.customer_plan     │
│ added  │ gold.dim_customer      │
│ added  │ gold.fact_orders       │
│ added  │ silver.customers       │
│ added  │ silver.orders          │
└────────┴────────────────────────┘
Checks:
  gold.customer_activity: key_not_null (generated), key_unique (generated)
  gold.customer_plan: key_not_null (generated), key_unique (generated), surrogate_key_unique (generated)
  gold.dim_customer: key_not_null (generated), key_unique (generated), surrogate_key_unique (generated)
  gold.fact_orders: key_not_null (generated), key_unique (generated)
  silver.customers: key_not_null (generated), key_unique (generated)
Hint: run 'lakana run --env dev' to run what you just deployed.
```

Run the project:

<!-- source: docs/examples/predict-churn/run.sh#run -->
```bash
lakana run --env dev
```

The command prints a line each time an asset changes state, then a summary and the checks:

<!-- output: predict-churn#run -->
```text
e4739c9c-3578-42fb-bfba-ed0643dea9da
gold.customer_activity  pending
gold.customer_plan  pending
gold.dim_customer  pending
gold.fact_orders  pending
silver.customers  pending
silver.orders  pending
silver.customers  running  attempt 1/3
gold.dim_customer  running  attempt 1/3
silver.customers  succeeded  attempt 1/3  1.0s
silver.orders  succeeded  attempt 1/3  1.0s
gold.customer_activity  succeeded  attempt 1/3  1.0s
gold.customer_plan  succeeded  attempt 1/3  1.0s
gold.dim_customer  succeeded  attempt 1/3  0.0s
gold.fact_orders  succeeded  attempt 1/3  0.0s
Run e4739c9c-3578-42fb-bfba-ed0643dea9da succeeded
┏━━━━━━━━━━━━━━━━━━━━━━━━┳━━━━━━━━━━━┳━━━━━━━━━┳━━━━━━━━━━┳━━━━━━┳━━━━━━━┓
┃ asset                  ┃ status    ┃ attempt ┃ duration ┃ rows ┃ error ┃
┡━━━━━━━━━━━━━━━━━━━━━━━━╇━━━━━━━━━━━╇━━━━━━━━━╇━━━━━━━━━━╇━━━━━━╇━━━━━━━┩
│ gold.customer_activity │ succeeded │ 1/3     │ 1.0s     │ 8000 │       │
│ gold.customer_plan     │ succeeded │ 1/3     │ 1.0s     │ 2000 │       │
│ gold.dim_customer      │ succeeded │ 1/3     │ 0.0s     │ 2000 │       │
│ gold.fact_orders       │ succeeded │ 1/3     │ 0.0s     │ 7143 │       │
│ silver.customers       │ succeeded │ 1/3     │ 1.0s     │ 2000 │       │
│ silver.orders          │ succeeded │ 1/3     │ 1.0s     │ 7143 │       │
└────────────────────────┴───────────┴─────────┴──────────┴──────┴───────┘

gold.customer_activity     passed   2 of 2 checks passed
  key_not_null (generated) passed
  key_unique (generated)   passed
gold.customer_plan                 passed   3 of 3 checks passed
  key_not_null (generated)         passed
  key_unique (generated)           passed
  surrogate_key_unique (generated) passed
gold.dim_customer                  passed   3 of 3 checks passed
  key_not_null (generated)         passed
  key_unique (generated)           passed
  surrogate_key_unique (generated) passed
gold.fact_orders           passed   2 of 2 checks passed
  key_not_null (generated) passed
  key_unique (generated)   passed
silver.customers           passed   2 of 2 checks passed
  key_not_null (generated) passed
  key_unique (generated)   passed
```

Look at one customer, `C-0007`. These are their orders:

<!-- source: docs/examples/predict-churn/run.sh#orders -->
```bash
lakana sql "SELECT order_id, ordered_at, amount FROM gold.fact_orders WHERE customer_id = 'C-0007' ORDER BY ordered_at"
```

<!-- output: predict-churn#orders -->
```text
┏━━━━━━━━━━┳━━━━━━━━━━━━┳━━━━━━━━┓
┃ order_id ┃ ordered_at ┃ amount ┃
┡━━━━━━━━━━╇━━━━━━━━━━━━╇━━━━━━━━┩
│ 72       │ 2025-11-16 │ 45.00  │
│ 73       │ 2025-12-15 │ 52.00  │
│ 70       │ 2026-02-17 │ 31.00  │
│ 71       │ 2026-03-18 │ 38.00  │
└──────────┴────────────┴────────┘
4 rows
```

And this is what the feature table knew about them on the first of each month. On 1 February it
counts the orders of November and December; the order of 17 February counts only from 1 March,
when it had happened:

<!-- source: docs/examples/predict-churn/run.sh#activity -->
```bash
lakana sql "SELECT known_at, orders_90d, revenue_90d FROM gold.customer_activity WHERE customer_id = 'C-0007' ORDER BY known_at"
```

<!-- output: predict-churn#activity -->
```text
┏━━━━━━━━━━━━┳━━━━━━━━━━━━┳━━━━━━━━━━━━━┓
┃ known_at   ┃ orders_90d ┃ revenue_90d ┃
┡━━━━━━━━━━━━╇━━━━━━━━━━━━╇━━━━━━━━━━━━━┩
│ 2026-01-01 │ 2.0        │ 97.0        │
│ 2026-02-01 │ 2.0        │ 97.0        │
│ 2026-03-01 │ 2.0        │ 83.0        │
│ 2026-04-01 │ 2.0        │ 69.0        │
└────────────┴────────────┴─────────────┘
4 rows
```

Where does each feature table come from? Ask the metadata graph for what feeds each one
(`--direction upstream`):

<!-- source: docs/examples/predict-churn/run.sh#features -->
```bash
lakana graph lineage gold.customer_activity --direction upstream --env dev
lakana graph lineage gold.customer_plan --direction upstream --env dev
```

The activity comes from the fact and the plan from the dimension, and both from silver:

<!-- output: predict-churn#features -->
```text
┏━━━━━━━━━━┳━━━━━━━━━━┳━━━━━━━┳━━━━━━━━━━━━━━━━━━━━━━━━┳━━━━━━━┳━━━━━━━━━━━━┓
┃ distance ┃ side     ┃ kind  ┃ name                   ┃ label ┃ repository ┃
┡━━━━━━━━━━╇━━━━━━━━━━╇━━━━━━━╇━━━━━━━━━━━━━━━━━━━━━━━━╇━━━━━━━╇━━━━━━━━━━━━┩
│ 0        │ start    │ table │ gold.customer_activity │       │ churn      │
│ 1        │ upstream │ asset │ gold.customer_activity │       │ churn      │
│ 1        │ upstream │ table │ gold.fact_orders       │       │ churn      │
│ 2        │ upstream │ asset │ gold.fact_orders       │       │ churn      │
│ 2        │ upstream │ table │ silver.orders          │       │ churn      │
│ 3        │ upstream │ asset │ silver.orders          │       │ churn      │
└──────────┴──────────┴───────┴────────────────────────┴───────┴────────────┘
side: upstream feeds the start, downstream is fed by it, both is on a loop through it, join is joined to a column start by a reference. A job or connection takes the side of the nearest asset it runs or serves, and is join when its assets lie upstream and downstream.
┏━━━━━━━━━━┳━━━━━━━━━━┳━━━━━━━┳━━━━━━━━━━━━━━━━━━━━┳━━━━━━━┳━━━━━━━━━━━━┓
┃ distance ┃ side     ┃ kind  ┃ name               ┃ label ┃ repository ┃
┡━━━━━━━━━━╇━━━━━━━━━━╇━━━━━━━╇━━━━━━━━━━━━━━━━━━━━╇━━━━━━━╇━━━━━━━━━━━━┩
│ 0        │ start    │ table │ gold.customer_plan │       │ churn      │
│ 1        │ upstream │ asset │ gold.customer_plan │       │ churn      │
│ 1        │ upstream │ table │ gold.dim_customer  │       │ churn      │
│ 2        │ upstream │ asset │ gold.dim_customer  │       │ churn      │
│ 2        │ upstream │ table │ silver.customers   │       │ churn      │
│ 3        │ upstream │ asset │ silver.customers   │       │ churn      │
└──────────┴──────────┴───────┴────────────────────┴───────┴────────────┘
side: upstream feeds the start, downstream is fed by it, both is on a loop through it, join is joined to a column start by a reference. A job or connection takes the side of the nearest asset it runs or serves, and is join when its assets lie upstream and downstream.
```

## A customer changes plan

On 15 February every customer whose number ends in 7 moved to the pro plan. The CRM's export says
so now. Replace the content of `assets/silver/customers.sql` with this; only the two `CASE`
expressions differ:

<!-- source: docs/examples/predict-churn/february/assets/silver/customers.sql -->
```sql
/* lakana
description: The shop's customers and their plans, as the CRM exports them; generated for the tutorial.
kind: dimension
grain: One row per customer.
key: customer_id
columns:
  plan: The customer's plan, basic, plus or pro.
  plan_since: The day the customer's current plan started.
*/
SELECT
  'C-' || lpad(CAST(n AS VARCHAR), 4, '0') AS customer_id,
  CASE
    WHEN n % 10 = 7 THEN 'pro'
    ELSE CASE n % 3 WHEN 0 THEN 'basic' WHEN 1 THEN 'plus' ELSE 'pro' END
  END AS plan,
  CASE WHEN n % 10 = 7 THEN DATE '2026-02-15' ELSE DATE '2025-10-01' END AS plan_since
FROM range(1, 2001) AS customers(n)
```

Commit, deploy and run again:

<!-- source: docs/examples/predict-churn/run.sh#plan-change -->
```bash
git commit -am "Customers ending in 7 moved to the pro plan on 15 February"
lakana deploy --env dev
lakana run --env dev
```

The run ends as before. Now look at the versions of `C-0007`'s plan:

<!-- source: docs/examples/predict-churn/run.sh#plan-history -->
```bash
lakana sql "SELECT customer_id, plan_price, strftime(timezone('UTC', valid_from), '%Y-%m-%d') AS valid_from, strftime(timezone('UTC', valid_to), '%Y-%m-%d') AS valid_to FROM gold.customer_plan WHERE customer_id = 'C-0007' ORDER BY valid_from"
```

<!-- output: predict-churn#plan-history -->
```text
┏━━━━━━━━━━━━━┳━━━━━━━━━━━━┳━━━━━━━━━━━━┳━━━━━━━━━━━━┓
┃ customer_id ┃ plan_price ┃ valid_from ┃ valid_to   ┃
┡━━━━━━━━━━━━━╇━━━━━━━━━━━━╇━━━━━━━━━━━━╇━━━━━━━━━━━━┩
│ C-0007      │ 20.0       │ 0001-01-01 │ 2026-02-15 │
│ C-0007      │ 40.0       │ 2026-02-15 │            │
└─────────────┴────────────┴────────────┴────────────┘
2 rows
```

The plus plan (20 euros) held until 15 February, and the pro plan (40 euros) since. The first
version reaches back to the earliest time, so that every order finds a version of its customer.
The query shows each start and end as a day in UTC.

## The spine and the training set

A model learns from examples: a customer at a moment, what was known about them then, and what
happened next. The **spine** lists the examples. Here it is each customer on 1 February and on
1 March 2026, and the **label**, the answer the model learns to predict: whether the customer
placed no order in the 30 days that followed (they **churned**). Create
`assets/gold/churn_spine.sql`:

<!-- source: docs/examples/predict-churn/training/assets/gold/churn_spine.sql -->
```sql
/* lakana
description: The customers and moments the churn model learns from, and whether each churned.
kind: fact
grain: One row per customer and moment.
key: [customer_id, as_of]
time: as_of
columns:
  as_of: The moment the model looks from, the first of February or of March 2026.
  churned: Whether the customer placed no order in the 30 days from `as_of`; the label.
*/
SELECT
  c.customer_id,
  m.as_of,
  count(o.order_id) = 0 AS churned
FROM gold.dim_customer AS c
CROSS JOIN (VALUES (DATE '2026-02-01'), (DATE '2026-03-01')) AS m(as_of)
LEFT JOIN gold.fact_orders AS o
  ON o.customer_id = c.customer_id
  AND o.ordered_at >= m.as_of
  AND o.ordered_at < m.as_of + INTERVAL 30 DAY
WHERE c.is_current
GROUP BY c.customer_id, m.as_of
```

A **training set** joins the spine to the feature tables "as of" each row's time: each row gets the
latest values known at its `as_of`, never a value from after it. To look at it before you train,
create `assets/gold/churn_training_rows.py`. It is a Python asset that writes its training set as
a table. `polars` is a library for tables, and `pl.DataFrame` is a table in memory:

<!-- source: docs/examples/predict-churn/training/assets/gold/churn_training_rows.py -->
```python
import polars as pl

import lakana
from lakana import asset


@asset(
    inputs={
        "train": lakana.training_set(
            spine="gold.churn_spine",
            features=["gold.customer_activity", "gold.customer_plan"],
        )
    }
)
def churn_training_rows(train: pl.DataFrame) -> pl.DataFrame:
    """The rows the churn model learns from, written as a table to look at."""
    return train
```

Commit, deploy and run the two new assets. `--select` names what to run. This first Python run
builds the project's environment, which can take a minute or more:

<!-- source: docs/examples/predict-churn/run.sh#training-rows -->
```bash
git add -A
git commit -m "The churn spine and the rows a model learns from"
lakana deploy --env dev
lakana run --env dev --select gold.churn_spine --select gold.churn_training_rows
```

Now look at `C-0007`'s two rows:

<!-- source: docs/examples/predict-churn/run.sh#training-c0007 -->
```bash
lakana sql "SELECT as_of, revenue_90d, orders_90d, plan_price, churned FROM gold.churn_training_rows WHERE customer_id = 'C-0007' ORDER BY as_of"
```

<!-- output: predict-churn#training-c0007 -->
```text
┏━━━━━━━━━━━━┳━━━━━━━━━━━━━┳━━━━━━━━━━━━┳━━━━━━━━━━━━┳━━━━━━━━━┓
┃ as_of      ┃ revenue_90d ┃ orders_90d ┃ plan_price ┃ churned ┃
┡━━━━━━━━━━━━╇━━━━━━━━━━━━━╇━━━━━━━━━━━━╇━━━━━━━━━━━━╇━━━━━━━━━┩
│ 2026-02-01 │ 97.0        │ 2.0        │ 20.0       │ False   │
│ 2026-03-01 │ 83.0        │ 2.0        │ 40.0       │ False   │
└────────────┴─────────────┴────────────┴────────────┴─────────┘
2 rows
```

On 1 February the row holds the revenue of November and December (97 euros) and the plus plan
(20 euros). The February order and the move to pro happened later, so only the 1 March row has
them. That is what "point-in-time correct" means: a model trained on these rows never learns from
the future. `C-0007` ordered again in the 30 days after each moment, so `churned` is false.

## The model

Create `assets/gold/churn_model.py`. It reads the same training set, and trains a
[scikit-learn](https://scikit-learn.org/) pipeline that scales the three features and fits a
logistic regression:

<!-- source: docs/examples/predict-churn/model/assets/gold/churn_model.py -->
```python
import polars as pl
from sklearn.linear_model import LogisticRegression
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler

import lakana
from lakana import asset

FEATURES = ["revenue_90d", "orders_90d", "plan_price"]
CLASS_WEIGHT = "balanced"


@asset(
    inputs={
        "train": lakana.training_set(
            spine="gold.churn_spine",
            features=["gold.customer_activity", "gold.customer_plan"],
        )
    },
    output="model",
    keep_versions=5,
)
def churn_model(train: pl.DataFrame) -> lakana.Model:
    """Who is likely to place no order in the next 30 days."""
    held_out = pl.col("customer_id").str.ends_with("0")
    fit, holdout = train.filter(~held_out), train.filter(held_out)
    model = make_pipeline(StandardScaler(), LogisticRegression(class_weight=CLASS_WEIGHT))
    model.fit(fit.select(FEATURES).to_numpy(), fit["churned"].to_numpy())
    scores = model.predict_proba(holdout.select(FEATURES).to_numpy())[:, 1]
    lakana.log_metrics(lakana.evaluate(holdout["churned"], scores, task="classification"))
    return lakana.Model(model, params={"class_weight": CLASS_WEIGHT}, features=FEATURES)
```

What each part does:

- `output="model"` says that the asset stores a **model**, not a table. Each run stores a new
  **version** of `gold.churn_model`, with a record of what it learned from: the training set's
  tables, at the snapshots the run read.
- The customers whose id ends in 0 are held out of the fit. `lakana.evaluate` scores the model on
  them, and `lakana.log_metrics` records the result on the version.
- `lakana.Model` wraps the trained model. `params` records the settings it was trained with, and
  `features` the columns it takes, in order. A scikit-learn model is stored with skops.
- `keep_versions=5` keeps the files of the five newest versions; a version that a pointer names is
  always kept.

Commit, deploy and train. The model is trained when you decide, by hand, and never in the job
that scores (you add that job below). So a scoring run always reads a version you chose:

<!-- source: docs/examples/predict-churn/run.sh#train -->
```bash
git add -A
git commit -m "A churn model"
lakana deploy --env dev
lakana run --env dev --select gold.churn_model
```

## Look at the model

List the models of `dev`:

<!-- source: docs/examples/predict-churn/run.sh#model-list -->
```bash
lakana model list --env dev
```

<!-- output: predict-churn#model-list -->
```text
┏━━━━━━━━━━━━━┳━━━━━━━━━━━┳━━━━━━━━━━━━━━━━━┳━━━━━━━━━━┳━━━━━━━━┳━━━━━━━━━━━┳━━━━━━━┳━━━━━━━━━━━━━━━━━━━━━━┓
┃ name        ┃ namespace ┃ current_version ┃ versions ┃ format ┃ runs_code ┃ drift ┃ trained              ┃
┡━━━━━━━━━━━━━╇━━━━━━━━━━━╇━━━━━━━━━━━━━━━━━╇━━━━━━━━━━╇━━━━━━━━╇━━━━━━━━━━━╇━━━━━━━╇━━━━━━━━━━━━━━━━━━━━━━┩
│ churn_model │ gold      │ 1               │ 1        │ skops  │ 0         │       │ 2026-12-12 10:35 UTC │
└─────────────┴───────────┴─────────────────┴──────────┴────────┴───────────┴───────┴──────────────────────┘
Not shown: defined in. Use --output json to see it.
```

`runs_code` counts the versions whose loading runs code; skops runs none. `drift` stays empty until
a scoring run compares what it scores with the training data. Show the newest version with its
record:

<!-- source: docs/examples/predict-churn/run.sh#version-show -->
```bash
lakana model version show gold.churn_model --env dev
```

<!-- output: predict-churn#version-show -->
```text
┌───────────────┬──────────────────────────────────────────────────────────────────────────────────────────────────────┐
│ version       │ 1                                                                                                    │
│ created_at    │ 2026-12-12T10:35:11.773717Z                                                                          │
│ format        │ skops                                                                                                │
│ runs_code     │ False                                                                                                │
│ library       │ scikit-learn 1.10.0                                                                                  │
│ model_class   │ sklearn.pipeline.Pipeline                                                                            │
│ features      │ revenue_90d (double), orders_90d (double), plan_price (double)                                       │
│ training_sets │ train: gold.churn_spine with gold.customer_activity, gold.customer_plan                              │
│ params        │ class_weight=balanced                                                                                │
│ metrics       │ accuracy=0.6575, auc=0.676279, brier=0.229082, f1=0.519298, log_loss=0.653618, positive_rate=0.405,  │
│               │ precision=0.45679, recall=0.601626                                                                   │
│ restricted    │                                                                                                      │
│ drift         │ no drift results                                                                                     │
│ commit_sha    │ ef91e532df9e7e06d4d9f80ea7355c9e8a983ab6                                                             │
│ run_id        │ b92f5899-6c16-4634-91a3-0da692d50edb                                                                 │
│ deleted_at    │                                                                                                      │
└───────────────┴──────────────────────────────────────────────────────────────────────────────────────────────────────┘
```

Each version is one training run: its run, its commit and its metrics. Your metrics may differ in
the last digits, and the scikit-learn version may differ too. The metrics are also rows of a table
beside the model, so you can compare versions in SQL:

<!-- source: docs/examples/predict-churn/run.sh#metrics -->
```bash
lakana sql "SELECT name, round(value, 3) AS value FROM gold.churn_model__metrics WHERE version = 1 ORDER BY name"
```

<!-- output: predict-churn#metrics -->
```text
┏━━━━━━━━━━━━━━━┳━━━━━━━┓
┃ name          ┃ value ┃
┡━━━━━━━━━━━━━━━╇━━━━━━━┩
│ accuracy      │ 0.657 │
│ auc           │ 0.676 │
│ brier         │ 0.229 │
│ f1            │ 0.519 │
│ log_loss      │ 0.654 │
│ positive_rate │ 0.405 │
│ precision     │ 0.457 │
│ recall        │ 0.602 │
└───────────────┴───────┘
8 rows
```

`auc` near 0.68 says that the model ranks a customer who churns above one who does not about two
times in three: better than chance, as you would expect from three simple features.

## The champion

A scoring asset should not take whatever version was trained last. A **pointer** names the version
to use in one environment. Add a `dev` section to the `environments` of `lakana.yaml`, so that it
reads:

<!-- source: docs/examples/predict-churn/pointers.yaml -->
```yaml
environments:
  prod:
    secrets_scan: block
  dev:
    models:
      pointers:
        gold.churn_model: {champion: 1}
```

Commit and deploy. The deploy says which pointer it set:

<!-- source: docs/examples/predict-churn/run.sh#pointers -->
```bash
git commit -am "Version 1 of the churn model is the champion in dev"
lakana deploy --env dev
```

<!-- output: predict-churn#pointers -->
```text
[master c5870ac] Version 1 of the churn model is the champion in dev
 1 file changed, 4 insertions(+)
Queued deploy bba41152-27e3-40ee-9079-f881d884caad
Deployed churn in dev at c5870ac7eb19db4807eda269edd90dbd1830f976
Checks:
  gold.churn_spine: key_not_null (generated), key_unique (generated)
  gold.customer_activity: key_not_null (generated), key_unique (generated)
  gold.customer_plan: key_not_null (generated), key_unique (generated), surrogate_key_unique (generated)
  gold.dim_customer: key_not_null (generated), key_unique (generated), surrogate_key_unique (generated)
  gold.fact_orders: key_not_null (generated), key_unique (generated)
  silver.customers: key_not_null (generated), key_unique (generated)
Model pointers:
  gold.churn_model champion: set to 1
Hint: run 'lakana run --env dev' to run what you just deployed.
```

Promoting another version later is the same: change the number, commit and deploy. The commit is
the record of who promoted what, and a revert rolls it back.

## Score on a schedule

Create `assets/gold/churn_scores.py`. It scores every customer of `silver.customers` with the
version the champion names:

<!-- source: docs/examples/predict-churn/scores/assets/gold/churn_scores.py -->
```python
import polars as pl

import lakana
from lakana import asset


@asset(
    inputs={
        "model": lakana.model_input("gold.churn_model", act="champion"),
        "rows": lakana.scoring_set(spine="silver.customers", model="model"),
    },
    predictions=lakana.prediction_columns(),
)
def churn_scores(model: lakana.Model, rows: pl.DataFrame) -> pl.DataFrame:
    """Each customer's chance to place no order in the next 30 days, by the champion."""
    x = rows.select(model.feature_names).to_numpy()
    return rows.select("customer_id").with_columns(
        churn_score=pl.Series(model.model.predict_proba(x)[:, 1])
    )
```

- `lakana.model_input("gold.churn_model", act="champion")` loads the version the pointer names,
  ready to use, as `model`.
- `lakana.scoring_set(spine="silver.customers", model="model")` gives each customer the features of
  that version, joined as the training set was, as of the run's time.
- `predictions=lakana.prediction_columns()` adds the columns that say where each score comes from:
  `model_version`, `model_pointer`, `act` (whether to act on the row) and `scored_at`.

A **job** is a named selection of assets with a schedule: Lakana starts it when the schedule says
so. This one rebuilds the data, the features and the scores every minute. It leaves out the spine,
the training rows and the model, so training stays by hand. A real job runs every night; a minute
lets you watch it. Add this to the end of `lakana.yaml`:

<!-- source: docs/examples/predict-churn/jobs.yaml -->
```yaml
jobs:
  score_churn:
    select: ["silver.*", "gold.fact_orders", "gold.dim_customer", "gold.customer_*", "gold.churn_scores"]
    upstream: false
    schedule: { cron: "* * * * *" }
```

Commit and deploy:

<!-- source: docs/examples/predict-churn/run.sh#schedule-deploy -->
```bash
git add -A
git commit -m "Score every customer every minute with the champion"
lakana deploy --env dev
```

<!-- output: predict-churn#schedule-deploy -->
```text
[master 8eedd4d] Score every customer every minute with the champion
 2 files changed, 24 insertions(+)
 create mode 100644 assets/gold/churn_scores.py
Queued deploy d04f73f7-1a39-4bf7-a83d-419a727880e7
Deployed churn in dev at 8eedd4d8d113a6100f61a671b9324c470c524a56
┏━━━━━━━━┳━━━━━━━━━━━━━━━━━━━┓
┃ change ┃ table             ┃
┡━━━━━━━━╇━━━━━━━━━━━━━━━━━━━┩
│ added  │ gold.churn_scores │
└────────┴───────────────────┘
Jobs:
  added score_churn
Checks:
  gold.churn_spine: key_not_null (generated), key_unique (generated)
  gold.customer_activity: key_not_null (generated), key_unique (generated)
  gold.customer_plan: key_not_null (generated), key_unique (generated), surrogate_key_unique (generated)
  gold.dim_customer: key_not_null (generated), key_unique (generated), surrogate_key_unique (generated)
  gold.fact_orders: key_not_null (generated), key_unique (generated)
  silver.customers: key_not_null (generated), key_unique (generated)
warning: job `score_churn` has a schedule but no run principal is bound in `dev`; it does not run until an admin binds one with `lakana deployment set-run-as`
Hint: run 'lakana run --env dev' to run what you just deployed.
```

A schedule needs somebody to run as: a **run principal**, which decides what the scheduled runs may
read and write. Without one the job does nothing, as the warning says. Create a service account,
give it the role of a data engineer in `dev`, and bind it to the deployment. The how-to
[Run a job on a schedule](../how-to/run-a-job-on-a-schedule.md) explains the choice:

<!-- source: docs/examples/predict-churn/run.sh#schedule-bind -->
```bash
lakana principal create etl-dev --type SERVICE_ACCOUNT
lakana grant create --principal etl-dev --role DATA_ENGINEER --kind ENVIRONMENT --env dev
lakana deployment set-run-as churn --env dev --principal etl-dev
```

<!-- output: predict-churn#schedule-bind -->
```text
Created service account etl-dev
It can do nothing yet. Next:
  lakana grant create --principal etl-dev --role ANALYST --kind ENVIRONMENT --env ENV
  lakana token issue etl-dev NAME
Created grant 7cbd6917-a9fa-41b3-82ce-42dc4556c484 (DATA_ENGINEER on environment dev) to etl-dev
┌────────────────────┬──────────────────────────────────────────┐
│ repository         │ churn                                    │
│ project_version_id │ 525589ef-43ab-44ba-b6ba-db70933f5c78     │
│ commit_sha         │ 8eedd4d8d113a6100f61a671b9324c470c524a56 │
│ updated_at         │ 2026-12-12T10:35:21.514235+00:00         │
│ run_as             │ etl-dev                                  │
└────────────────────┴──────────────────────────────────────────┘
```

Wait for the next full minute, and a few seconds more for the run. Then list the job's runs that
succeeded:

<!-- source: docs/examples/predict-churn/run.sh#schedule-runs -->
```bash
lakana runs list --env dev --job score_churn --status succeeded --limit 1
```

<!-- output: predict-churn#schedule-runs -->
```text
┏━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━┳━━━━━━━━━━━━┳━━━━━━━━━━━━━┳━━━━━━━━━━━┳━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━┓
┃ id                                   ┃ repository ┃ job         ┃ status    ┃ created_at                       ┃
┡━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━╇━━━━━━━━━━━━╇━━━━━━━━━━━━━╇━━━━━━━━━━━╇━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━┩
│ 3092ef99-c70f-4288-ac94-e4160e7aaf0d │ churn      │ score_churn │ succeeded │ 2026-12-12T10:36:00.083442+00:00 │
└──────────────────────────────────────┴────────────┴─────────────┴───────────┴──────────────────────────────────┘
Not shown: finished_at, run_as, kind, trigger. Use --output json to see them.
```

Show the run, where `$RUN_ID` stands for the `id` in the list:

<!-- source: docs/examples/predict-churn/run.sh#schedule-run -->
```bash
lakana runs show "$RUN_ID" --env dev
```

<!-- output: predict-churn#schedule-run -->
```text
┌─────────────────────┬──────────────────────────────────────────┐
│ id                  │ 3092ef99-c70f-4288-ac94-e4160e7aaf0d     │
│ repository          │ churn                                    │
│ commit_sha          │ 8eedd4d8d113a6100f61a671b9324c470c524a56 │
│ kind                │ selection                                │
│ job                 │ score_churn                              │
│ trigger             │ schedule                                 │
│ scheduled_for       │ 2026-12-12T10:36:00+00:00                │
│ missed              │ 0                                        │
│ status              │ succeeded                                │
│ cancel_requested    │ False                                    │
│ triggered_by        │ etl-dev                                  │
│ run_as              │ etl-dev                                  │
│ resumed_from_run_id │                                          │
│ error_message       │                                          │
│ created_at          │ 2026-12-12T10:36:00.083442+00:00         │
│ started_at          │ 2026-12-12T10:36:01+00:00                │
│ finished_at         │ 2026-12-12T10:36:11+00:00                │
└─────────────────────┴──────────────────────────────────────────┘
┏━━━━━━━━━━━━━━━━━━━━━━━━┳━━━━━━━━━━━┳━━━━━━━━━┳━━━━━━━━━━┳━━━━━━┳━━━━━━━┓
┃ asset                  ┃ status    ┃ attempt ┃ duration ┃ rows ┃ error ┃
┡━━━━━━━━━━━━━━━━━━━━━━━━╇━━━━━━━━━━━╇━━━━━━━━━╇━━━━━━━━━━╇━━━━━━╇━━━━━━━┩
│ gold.churn_scores      │ succeeded │ 1/3     │ 3.0s     │ 2000 │       │
│ gold.customer_activity │ succeeded │ 1/3     │ 1.0s     │ 8000 │       │
│ gold.customer_plan     │ succeeded │ 1/3     │ 1.0s     │ 0    │       │
│ gold.dim_customer      │ succeeded │ 1/3     │ 0.0s     │ 0    │       │
│ gold.fact_orders       │ succeeded │ 1/3     │ 1.0s     │ 7143 │       │
│ silver.customers       │ succeeded │ 1/3     │ 0.0s     │ 2000 │       │
│ silver.orders          │ succeeded │ 1/3     │ 0.0s     │ 7143 │       │
└────────────────────────┴───────────┴─────────┴──────────┴──────┴───────┘

Resources used (peak memory, processor time, bytes read):
  gold.churn_scores attempt 1: 255 MiB · 5.1 s CPU · 90.9 KiB read
  gold.customer_activity attempt 1: 120 MiB · 0.2 s CPU · 68.4 KiB read
  gold.customer_plan attempt 1: 113 MiB · 0.2 s CPU · 34.6 KiB read
  gold.dim_customer attempt 1: 112 MiB · 0.2 s CPU · 9.3 KiB read
  gold.fact_orders attempt 1: 113 MiB · 0.2 s CPU · 68.4 KiB read
  silver.customers attempt 1: 111 MiB · 0.2 s CPU · 0 B read
  silver.orders attempt 1: 113 MiB · 0.2 s CPU · 0 B read

gold.customer_activity     passed   2 of 2 checks passed
  key_not_null (generated) passed
  key_unique (generated)   passed
gold.customer_plan                 passed   3 of 3 checks passed
  key_not_null (generated)         passed
  key_unique (generated)           passed
  surrogate_key_unique (generated) passed
gold.dim_customer                  passed   3 of 3 checks passed
  key_not_null (generated)         passed
  key_unique (generated)           passed
  surrogate_key_unique (generated) passed
gold.fact_orders           passed   2 of 2 checks passed
  key_not_null (generated) passed
  key_unique (generated)   passed
silver.customers           passed   2 of 2 checks passed
  key_not_null (generated) passed
  key_unique (generated)   passed
```

`trigger` is `schedule`: nobody ran `lakana run`. The run ran as `etl-dev`, rebuilt the data and
the features, and wrote 2,000 scores. `gold.dim_customer` and `gold.customer_plan` show 0 rows: a
history table writes only the versions that changed, and no plan changed since the last run.
`gold.churn_model` is not among the tasks.

## Read the predictions

<!-- source: docs/examples/predict-churn/run.sh#scores -->
```bash
lakana sql "SELECT model_version, model_pointer, act, count(*) AS customers, round(avg(churn_score), 2) AS average FROM gold.churn_scores GROUP BY ALL"
```

<!-- output: predict-churn#scores -->
```text
┏━━━━━━━━━━━━━━━┳━━━━━━━━━━━━━━━┳━━━━━━┳━━━━━━━━━━━┳━━━━━━━━━┓
┃ model_version ┃ model_pointer ┃ act  ┃ customers ┃ average ┃
┡━━━━━━━━━━━━━━━╇━━━━━━━━━━━━━━━╇━━━━━━╇━━━━━━━━━━━╇━━━━━━━━━┩
│ 1             │ champion      │ True │ 2000      │ 0.48    │
└───────────────┴───────────────┴──────┴───────────┴─────────┘
1 rows
```

Every customer has one score, from version 1, which the `champion` named when the run started. All
rows are to be acted on (`act`). In the second part of this tutorial a challenger scores beside
the champion in the same table, with `act` false.

## Who sees what

The scores are for the people who act on them, such as a team that calls customers before they
leave. They need the scores, and not the model, its training data or its metrics. Create an
analyst, Ana, who may run queries in `dev` and read `gold.churn_scores`, and nothing else, and give
her a token:

<!-- source: docs/examples/predict-churn/run.sh#analyst -->
```bash
lakana principal create ana --type USER
lakana grant create --principal ana --action SUBMIT_QUERY --kind ENVIRONMENT --env dev
lakana grant create --principal ana --action READ_TABLE --kind TABLE --env dev --namespace gold --table churn_scores
lakana token issue ana ana-laptop
```

`lakana principal create` suggests granting `ANALYST` on the environment. Do not follow that hint
here: `ANALYST` on `dev` lets Ana read every table in `dev`, the model, its metrics and the
training rows included. The two grants above give her only what she needs.

<!-- output: predict-churn#analyst -->
```text
Created user ana
It can do nothing yet. Next:
  lakana grant create --principal ana --role ANALYST --kind ENVIRONMENT --env ENV
  lakana token issue ana NAME
Created grant 8814c5fd-2c00-44eb-a5b5-11353893596e (SUBMIT_QUERY on environment dev) to ana
Created grant 8c0bd2df-0611-4650-9bc4-eb16c3a7f967 (READ_TABLE on table gold.churn_scores in environment dev) to ana
Store this token now: it can't be shown again.
Give this token to ana over a trusted channel; they run `lakana login`.
Issued token 73af932167a4d623 (ana-laptop) for ana; it expires on 2027-03-12 10:36 UTC
Token: lakana_pat_73af932167a4d623_<secret>
```

On her own machine Ana would sign in with this token, as in
[Give a second person access](../how-to/give-a-second-person-access.md). To try it on yours, sign
her in to a profile of her own, `ana`, beside your own profile `local`. `$TOKEN` is the token, and
`$URL` the address of your instance, `http://localhost:8765` unless you started it on another port
(`lakana profile list` shows it):

<!-- source: docs/examples/predict-churn/run.sh#analyst-login -->
```bash
printf '%s\n' "$TOKEN" | lakana login --profile ana --url "$URL" --env dev --token-stdin
```

<!-- output: predict-churn#analyst-login -->
```text
Logged in as ana (USER) at http://127.0.0.1:44059; saved profile 'ana'
```

The login does not switch profiles: a command without `--profile ana` still runs as you. Each of
Ana's commands below names her profile. She reads the customers most likely to leave:

<!-- source: docs/examples/predict-churn/run.sh#analyst-reads -->
```bash
lakana --profile ana sql "SELECT customer_id, round(churn_score, 2) AS churn_score FROM gold.churn_scores WHERE act ORDER BY churn_score DESC, customer_id LIMIT 3"
```

<!-- output: predict-churn#analyst-reads -->
```text
┏━━━━━━━━━━━━━┳━━━━━━━━━━━━━┓
┃ customer_id ┃ churn_score ┃
┡━━━━━━━━━━━━━╇━━━━━━━━━━━━━┩
│ C-0025      │ 0.77        │
│ C-0033      │ 0.77        │
│ C-0046      │ 0.77        │
└─────────────┴─────────────┘
3 rows
```

The model is refused:

<!-- source: docs/examples/predict-churn/run.sh#analyst-refused -->
```bash
lakana --profile ana model show gold.churn_model
```

<!-- output: predict-churn#analyst-refused -->
```text
Error: 'ana' may not READ_TABLE this.
```

The command ends with exit code 5. A model that does not exist answers with the same words, so the
refusal does not tell Ana that `gold.churn_model` exists. Its versions, its drift and the training
rows are refused to her as well. Give read access to a model only to those who may see what it was
trained on: its record names its features, and its file can reveal more
([a model reveals what it was trained on](../explanation/artifacts.md#access-is-all-or-nothing-and-a-model-reveals-what-it-was-trained-on)).

## Where predictions come from

Back as yourself, ask where the scores come from:

<!-- source: docs/examples/predict-churn/run.sh#lineage -->
```bash
lakana table lineage gold.churn_scores --env dev
```

<!-- output: predict-churn#lineage -->
```text
gold.churn_scores
├── gold.churn_model [artifact]
│   ├── gold.churn_spine
│   │   ├── gold.dim_customer
│   │   │   └── silver.customers
│   │   └── gold.fact_orders
│   │       └── silver.orders
│   ├── gold.customer_activity
│   │   └── gold.fact_orders (see above)
│   └── gold.customer_plan
│       └── gold.dim_customer (see above)
├── gold.customer_activity (see above)
├── gold.customer_plan (see above)
└── silver.customers (see above)
```

The scores come from the model, which Lakana shows as an artifact, the kind of stored file a model
is, and from the customers they score and the features joined to them. The model comes from the
spine and the two feature tables. Each step names exact versions: with `--output json` the edge
from the model carries the number of the version that scored, and the edges into the model carry
the snapshots of the tables that version was trained on, the same snapshots its record lists as
its inputs. In the web interface, open **Models**, then `gold.churn_model`, then version 1 on its
**Versions** tab: the version's lineage there shows the same. Ana's lineage of `gold.churn_scores`
names none of the tables behind it: lineage shows only what its reader may read.

## Pause the job

The job keeps scoring every minute. Pause it when you have seen enough, as in
[Run a job on a schedule](../how-to/run-a-job-on-a-schedule.md):

<!-- source: docs/examples/predict-churn/run.sh#schedule-pause -->
```bash
lakana job pause score_churn --env dev
```

<!-- output: predict-churn#schedule-pause -->
```text
Paused score_churn in dev; resume it with 'lakana job resume score_churn --env dev'.
```

## What you built

From an orders table and a customers table you built a fact and a history dimension in gold, two
feature tables that know from when each value held, a training set that never sees the future, a
model stored in a safe format with what it learned from, a champion pointer in git, and a job that
scores every customer into gold as a service account. An analyst reads the scores and nothing
else, and every score leads back to the model version and the data it was trained on.

## Stop the instance

If you go on with [the second part](compare-test-and-watch-a-model.md), leave the instance running
and keep the folder `~/churn`. Otherwise go to the terminal where the instance runs and press
Ctrl-C, or run `lakana server stop` from any terminal. Your tables and your model stay where they
are, and `lakana server start --local` brings the instance back with them. Delete the folder
`~/churn` when you no longer need it.

## Where next

- [Compare, test and watch a model](compare-test-and-watch-a-model.md), the tutorial's second
  part, judges a challenger in shadow, catches a shift in the data with a drift alert, and runs an
  A/B test on this project.
- [Look at a model in the web interface](../how-to/look-at-a-model.md) shows the Models area.
- [Build a training set](../how-to/build-a-training-set.md) and
  [Feature tables](../reference/features.md) say every rule of the point-in-time join.
- [Models](../reference/models.md) lists what a version records, who may read it, and every
  command.
- [Train a scikit-learn model and score with it](../how-to/models-with-scikit-learn.md) stores a
  model as a plain artifact file, for a library Lakana has no model format for.
