# Feature tables

A feature table holds values about an entity that change over time: a customer's revenue, a
machine's temperature, a product's price. A model reads them later "as of" a moment, so that it
learns only from what was known then. `kind: feature` declares such a table in gold: its `key:`
names the entity each value is about, and its time says from when each value holds.

The example on this page is in `docs/examples/features`: an event-time feature table and one that
keeps history, both read from the orders in silver.

## The two ways to give its time

### An event time

`time:` names the column from which each row's values hold. One row is the entity at that time,
so `key:` names the entity alone, never the time:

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

The time is the moment the value was known, not the day or period it describes. A day's revenue
is complete only when the day is over, so it is stamped with the midnight after it; stamped with
its own day (a `date` is midnight at the start of the day), it would be seen from the first
moment of that day, before the day's later orders were placed. In general, an aggregate's time
is when its window closes.

The `time:` column is a `date` (midnight UTC), a `timestamp` (read as UTC) or a `timestamptz`.
An event-time feature table is written with `write: replace` (as here) or `write: append` (with
`watermark:`): a `write: merge` matches rows on `key:` alone, and would overwrite each entity's
earlier values. Append only closed windows: a run during a day that appended that day's partial
total would never add the rest of the day's orders, since the next run appends only rows past
the watermark.

### The versions of a history table

A feature table written with `write: history` keeps every version of its rows, and the versions'
`valid_from` and `valid_to` are its time; it takes no `time:`:

<!-- source: docs/examples/features/project/assets/gold/customer_segments.sql -->
```sql
/* lakana
description: Each customer's segment, with every earlier segment kept.
kind: feature
grain: One row per customer and version of their segment.
key: customer_id
write: history
*/
SELECT customer_id, CASE WHEN SUM(amount) >= 100 THEN 'large' ELSE 'small' END AS segment
FROM silver.orders
GROUP BY customer_id
```

The `SELECT` returns each entity's current values, and each run opens a version when they change.
What a run does, the columns it adds and the header keys `valid_from:` and `close_missing:` are in
[Keeping the history of a dimension](history.md), which applies to a feature table alike.

## What the deploy refuses

In the default layers a feature table is a gold table, within the
[layer rules](../how-to/keep-layers-apart.md): it reads silver and gold, never bronze. The
deploy refuses its header with one of these texts (`gold.customer_features` stands for the
asset's table):

| The deploy says | When |
|---|---|
| ``Asset `gold.customer_features` is a feature table and needs its time: `time: <column>` names the column from which each row's values hold, or `write: history` keeps versions whose `valid_from` and `valid_to` are the time.`` | Neither `time:` nor `write: history`. |
| ``Asset `gold.customer_features` is a feature table and needs `key:`, the columns that name the entity each value is about (such as `customer_id`).`` | No `key:`. |
| ``Asset `gold.customer_features` is a feature table and needs `key:`, the columns that name the entity each value is about (such as `customer_id`); `key: none` is not allowed for a feature table.`` | `key: none`. |
| ``` `time:` column `event_time` is also in `key:`; for a feature table `key:` names the entity alone (such as `customer_id`) and `time:` the moment. Remove `event_time` from `key:`. ``` | The `time:` column is in `key:`. |
| ``` `time:` says from when a feature row's values hold; with `write: history` the versions' `valid_from` and `valid_to` say that. Remove `time:`. ``` | `time:` with `write: history`. |
| ``` `write: merge` merges on `key:` alone, which would overwrite a feature table's earlier values; use `write: append` with `watermark: event_time`, or `write: replace` ``` | `time:` with `write: merge`. |
| ``` `time:` is for a feature table or a fact; declare `kind: feature` or `kind: fact`, or remove `time:` ``` | `time:` on another kind, or without `kind:`. |

A feature table also needs `grain:`, as a fact and a dimension do. Every rule of the header is in
[Rules for each kind](asset-front-matter.md#rules-for-each-kind).

In the example, the revenue table's time is put in its key as well:

<!-- source: docs/examples/features/refused/customer_revenue.sql -->
```sql
/* lakana
description: Each customer's revenue per day, known once the day is over.
kind: feature
grain: One row per customer and day.
key: [customer_id, event_time]
time: event_time
*/
SELECT
  customer_id,
  CAST(ordered_at + INTERVAL 1 DAY AS TIMESTAMP) AS event_time,
  SUM(amount) AS revenue
FROM silver.orders
GROUP BY customer_id, ordered_at
```

<!-- source: docs/examples/features/run.sh#refused -->
```bash
lakana deploy --env dev --dry-run
```

<!-- output: features#refused -->
```text
Queued dry run 8d3e2175-e7aa-4053-8f00-729068a107e6
Error: assets/gold/customer_revenue.sql:1: `time:` column `event_time` is also in `key:`; for a feature table `key:`
names the entity alone (such as `customer_id`) and `time:` the moment. Remove `event_time` from `key:`.
```

## The generated checks

A deploy generates `key_unique` and `key_not_null` for an event-time feature table over `key:`
and `time:` together: one value per entity and time, and no entity or time left empty. The
checks of the example's run, where `$RUN_ID` stands for the run's identifier (the newest run
that `lakana runs list --env dev` lists):

<!-- source: docs/examples/features/run.sh#check-list -->
```bash
lakana check list --env dev --run "$RUN_ID" --table gold.customer_revenue
```

<!-- output: features#check-list -->
```text
┏━━━━━━━━━━┳━━━━━━━━━━━━━━━━━━━━━━━┳━━━━━━━━━━━━━━━━━━━━━━━━━━┳━━━━━━━━━┳━━━━━━┳━━━━━━━━━━━━━━━━━━━━━━━━━━━┓
┃ run      ┃ table                 ┃ check                    ┃ outcome ┃ rows ┃ finished_at               ┃
┡━━━━━━━━━━╇━━━━━━━━━━━━━━━━━━━━━━━╇━━━━━━━━━━━━━━━━━━━━━━━━━━╇━━━━━━━━━╇━━━━━━╇━━━━━━━━━━━━━━━━━━━━━━━━━━━┩
│ 1c7e5901 │ gold.customer_revenue │ key_not_null (generated) │ passed  │ 0    │ 2026-11-29T10:19:41+00:00 │
│ 1c7e5901 │ gold.customer_revenue │ key_unique (generated)   │ passed  │ 0    │ 2026-11-29T10:19:41+00:00 │
└──────────┴───────────────────────┴──────────────────────────┴─────────┴──────┴───────────────────────────┘
Not shown: on_failure. Use --output json to see it.
```

A feature table that keeps history gets the checks of a history table instead
([Generated checks](checks.md#generated-checks)).

Before the key checks count, the worker checks that the `time:` column is there and is a date or
a timestamp. A time read as text, as from a CSV file, makes both checks `errored` with
``The `time:` column `day` of gold.customer_features has type string; a feature table's time
must be a date or a timestamp. Cast it in the asset, for example `CAST("day" AS TIMESTAMP)`, and
deploy again.``, rather than compare text. The other texts are in
[Before a generated check counts](checks.md#before-a-generated-check-counts).

## What "as of" means

A value holds from its time on. These are the rules a read "as of" a moment `t` follows:

- An event-time feature row holds from its time, inclusive: at `t` the entity has the latest of
  its rows whose time is `<= t`. A row at exactly `t` is seen.
- A version of a history feature table holds from `valid_from` up to, not including, `valid_to`:
  it is valid at `t` when `valid_from <= t < valid_to`. Between a closed version and the entity's
  return there is no value.
  The join adds no spine row and drops none, except when versions of one entity overlap, which
  can happen when the history key checks are set to `warn`: the interval join then adds a row for
  each version valid at `t`.
- An outcome ("churned within 30 days") counts when it is after `t` and at most the window
  later: in `(t, t + within]`. An outcome at exactly `t` does not count.
- A date, a timestamp and a timestamp with time zone are compared as instants in UTC, so the
  answer does not depend on a session's time zone.

## `time:` on a fact

A fact may declare `time:` too, the column that says when each row happened. A spine (the
entities and moments a model learns about) or an outcome table is usually a fact. In this
release `time:` on a fact generates no check; training sets, which arrive in a later release,
read it.

## What is not available yet

Training sets, which join a spine to feature tables "as of" each of its rows' times by the rules
above, will come with `lakana.training_set` in a later release; it is not available yet.

## The manifest

A project in which an asset declares `kind: feature` or `time:` deploys manifest version 15,
which needs workers of the release that introduced it or later; every other project keeps its
version. Upgrade the server and every worker first
([Notes for the next release](../explanation/upgrades.md#notes-for-the-next-release)).
