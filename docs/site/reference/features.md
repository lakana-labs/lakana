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
  each version valid at `t`. A training set therefore refuses such a table
  ([below](#what-the-deploy-refuses-in-a-training-set)).
- An outcome ("churned within 30 days") counts when it is after `t` and at most the window
  later: in `(t, t + within]`. An outcome at exactly `t` does not count.
- A date, a timestamp and a timestamp with time zone are compared as instants in UTC, so the
  answer does not depend on a session's time zone.

**A feature row's time is the moment its value was known** ([An event time](#an-event-time)).
A feature row joins a spine row only if the feature row's time is at or before the spine row's
time (`<=`, so a row stamped at exactly the spine row's time is seen), so the stamp decides what
was really known: a daily total stamped with its own day would be seen by a spine row at 09:00
on that day, before the day's later orders happened. In the same way, a `DATE` spine time is the
start of its day.

Two more cases decide what a row sees:

- **Repeated rows under `warn`.** When an event-time feature table holds two rows for one entity
  and one time, which its generated `key_unique` check refuses unless its key checks are set to
  `warn`, the join takes one of them, and which one is not defined. The value can differ between
  two reads of the same tables.
- **Masks.** The join runs on the values the run's principal may see. A column mask on a feature
  table's key or time, or on the spine's key or time, changes what the join matches: a mask that
  gives every row the same time makes all of them known from that moment, and a masked key
  matches no spine row, or the wrong one. Do not mask the key or time columns of a training set's
  tables for the principal its runs run as.

## `time:` on a fact

A fact may declare `time:` too, the column that says when each row happened. A spine (the
entities and moments a model learns about) or an outcome table is usually a fact. In this
release `time:` on a fact generates no check; a [training set](#training-sets) reads it as its
spine's time.

## Training sets

A training set joins a **spine** (the entities and moments a model learns from, usually a fact
with its label) to feature tables "as of" each spine row's time, by the rules above, so that no
row sees a value from after its time. A Python asset declares it as one of its inputs; its
parameter receives the joined rows as one `polars.DataFrame`. The how-to
[Build a training set](../how-to/build-a-training-set.md) walks through an example.

### The call

`lakana.training_set(*, spine, features, time=None)`, written in `@asset(inputs={...})`:

| Argument | What it is |
|---|---|
| `spine` | A table or view the training set's rows come from, such as `gold.churn_spine`: an asset of the project, or a table of the environment you may read. |
| `features` | Feature tables (`kind: feature`), such as `gold.customer_revenue`, which give every column but their key, their time and (for history) the columns history adds; or `table.column` names, such as `gold.customer_revenue.revenue`, which give that column. |
| `time` | The spine's time column. Without it, the spine's own `time:` is used. |

The deploy reads the call without running the file, so it is written as a literal: with
`import lakana` as `lakana.training_set(spine=..., features=[...])`, or with
`from lakana import training_set` as `training_set(...)`. An alias, a variable, a list built by
code and positional arguments are refused, each in one line.

### The join's rules

- **Entities match by name.** The spine has a column of the same name for each key column of
  each feature table.
- **Time is inclusive** for an event-time feature table: a spine row at `t` sees the latest row
  whose time is `<= t`, a row at exactly `t` too.
- **History is half-open:** a version is seen at `t` when `valid_from <= t < valid_to`.
- **Every spine row stays**, once: a spine row with no feature value gets `NULL` for it. The
  spine keeps all of its columns, the label too.
- **Names** in the result are the columns' own, without a table prefix. Names are compared
  ignoring case, as the query engine binds them: `revenue` and `Revenue` are one name.
- **The order** is fixed: the rows are sorted by every column (`ORDER BY ALL`), so the same
  inputs give the same frame.
- **Grants apply** as for every input: the run principal's grants, row filters and column masks
  hold, and the task's token may read only the tables its training sets name.

### What the deploy refuses in a training set

Each is one issue of the deploy, with what to change:

| Refused | The deploy says |
|---|---|
| The call written in a way the deploy cannot read | ``Training set `train`: write it as `lakana.training_set(spine=..., features=[...])` with `import lakana`, or as `training_set(...)` with `from lakana import training_set`; aliases, variables and positional arguments are not resolved`` |
| More than 100 names in `features` | ``Training set `train`: features= lists 101 names; at most 100 can be joined in one training set: name whole feature tables instead of their columns, or combine features in fewer feature assets`` |
| A name listed twice | ``Training set `train`: features= lists `gold.f` twice; list it once`` |
| A table listed whole and by column | ``Training set `train`: `gold.f` is listed whole and by column; list it once.`` |
| A name that reads as a table and as a column of a shorter table | ``Training set `train`: feature `gold.f.x`: `gold.f.x` is a table, and so is `gold.f`, which has a column `x`; rename one of them so that the feature names one thing.`` |
| More than 16 feature tables | ``Training set `train` joins 17 feature tables; at most 16 can be joined in one training set: combine some of them in one feature asset.`` |
| A spine that is missing, or that you may not read | ``Training set `train`: spine `gold.s` does not exist in environment `dev`, or you may not read it; build it first, or ask for READ_TABLE on it.`` |
| A feature that names no table you may read | ``Training set `train`: feature `gold.f` names no table in environment `dev` that you may read; build it first, or ask for READ_TABLE on it.`` |
| An artifact as spine or feature | ``Training set `train`: `models.m` is an artifact, not a table; name a table or a view.`` |
| A spine with no time | ``Training set `train`: say which column of `gold.s` holds each row's time: declare `time:` in its asset, or write `lakana.training_set(..., time="<column>")`.`` |
| A spine time that is not a column | ``Training set `train`: `gold.s` has no column `as_of`; name one of its columns in `time=`.`` |
| A table that is not a feature table | ``Training set `train`: `gold.f` is not a feature table; declare `kind: feature` with its key and time in its asset, or build a feature table from it.`` |
| A history feature table that sets `checks: key: warn` (its versions could overlap and add rows) | ``Training set `train`: the history feature `gold.f` sets `checks: key: warn`, so overlapping versions could add rows to the training set of `gold.m`. Set `checks: key: block` for `gold.f`, or remove the setting, and deploy again.`` "Or remove the setting" is left out when the default it would fall back to is `warn` too, or is not known (a table of another repository). |
| A history feature table whose key checks run in `warn` by default: it sets no `checks: key`, and its project's `checks.on_failure` (or the environment's) is `warn` | ``Training set `train`: the key checks of the history feature `gold.f` run in `warn`, its project's `checks.on_failure`, so overlapping versions could add rows to the training set of `gold.m`. Set `checks: key: block` for `gold.f` and deploy again.`` |
| A column that does not exist | ``Training set `train`: `gold.f` has no column `x`; name one of its columns.`` |
| A key or time column taken by name | ``Training set `train`: `gold.f.day` is its entity key or time, which the spine already holds; name a value column.`` |
| One column named twice in another case | ``Training set `train`: `gold.f.a` and `gold.f.A` name one column of `gold.f` (names are compared ignoring case); list it once.`` |
| A spine without a feature table's key | ``Training set `train`: the spine `gold.s` has no column `customer_id`, the entity key of `gold.f`; add it to the spine.`` |
| A column that two sources give | ``Training set `train`: column `segment` comes from both `gold.f` and `gold.g`; take the one you need by name (`gold.g.<column>` or `gold.f.<column>`), or rename it in its asset.`` |
| The asset's own table as spine or feature | ``Training set `train` reads `gold.m`, the table this asset writes; an asset's own output can be neither its spine nor its feature: remove `gold.m` from the training set.`` |
| The spine named as a feature too | ``Training set `train`: `gold.s` is both its spine and a feature table; the spine already gives every column it has, so remove `gold.s` from `features`.`` |
| A cycle through a feature asset that reads the model's output | the deploy's cycle issue, which names the tables of the cycle |

The `time=` argument must be a name: `time=` that is not a string, an empty string or a name
that is not an identifier is refused with the texts `lakana.training_set` itself raises, after the training
set's name, such as
``Training set `train`: time= must be a string: name the spine's time column, as in time="as_of"``.

### Limits

- At most 100 names in `features` and 16 distinct feature tables (each is one join).
- A training set is read whole into the task's memory, so its size is bounded by the query
  result limit. Over it, or when the worker runs out of memory, the run says to use a smaller
  spine (fewer rows or a narrower time range) or fewer features or columns. A training set larger
  than that can be read in batches instead: wrap it in `lakana.batched(...)`, as in
  `inputs={"train": lakana.batched(lakana.training_set(spine=..., features=[...]), rows=50_000)}`,
  and train one batch at a time ([Batches](python-assets.md#batches)).
- The resolution is frozen at deploy: the key and time of another repository's feature table are
  read from its current deploy. After a change there, deploy this project again.

### At run time

The worker checks the spine's time column before the read. These fail the task for good, with
the code `query_invalid`:

- ``Training set `train`: the spine `gold.s` has no time column `as_of`. Add the column to the
  spine asset, or name the spine's time column with `time=` in the training set, and deploy
  again.``
- ``Training set `train`: the time column `as_of` of the spine `gold.s` is string, not a date or
  a timestamp. Cast it in the spine asset, for example `CAST("as_of" AS TIMESTAMP)`, and deploy
  again.``

The task then reads the training set through the query API, as the run principal. A failed read
names the parameter and the tables:
`reading input 'train' (training set of gold.churn_spine, gold.customer_revenue) failed: ...`.

- **A refusal does not name the table.** When the run principal may not read one of the tables,
  the read fails with `Resolving the tables this query reads failed (PermissionDenied).`: the
  query names several tables, and the refusal does not say which. The message goes on: ``The
  run's principal needs READ_TABLE on each of these tables, and each must be named in the
  training set: ask an administrator of the environment to grant READ_TABLE on the table it may
  not read (lakana grant create), or remove that table from the training set.`` To find the
  table, list the run principal's grants (`lakana grant list`), or see
  [Why may (or may not) someone do this?](../how-to/why-may-someone-do-this.md).
- **A query error** (for example a feature table's time column read as text) ends with ``Check
  that the spine's time column and each feature table's time are a date or a timestamp, and that
  the spine has every feature table's key columns.``
- **A column twice** in the result, which the deploy cannot see when a feature table's columns
  are not known before its first run (a Python feature asset): ``Training set `train`: column
  `segment` appears more than once (from the spine and a feature table, or from two feature
  tables); take the columns you need by name (`table.column`), or rename one in its asset``.

The written table's lineage names the spine and each feature table as its sources.

## Scoring sets

A scoring set (`lakana.scoring_set(spine=..., model=...)`) uses the same join as a training set,
with the feature tables and columns of the model version a scoring asset loads instead of a list
of its own. A spine without `time=` is joined as of the run's time: when the run was scheduled,
else when it started, the same instant for every task of the run. Its rules, its messages and the
deploy's checks are in [Models](models.md#scoring-sets).

## The manifest

A project in which an asset declares `kind: feature`, `time:` or a training set deploys manifest
version 15, which needs workers of the release that introduced it or later; every other project
keeps its version. A task with a training set gets task description version 5, which a project
locked with an earlier `lakana` refuses, naming the field: lock it with the `lakana` of this
release. A training set read in batches (`lakana.batched`) makes it version 16 and description
version 6 ([Batches](python-assets.md#batches)). Upgrade the server and every worker first
([Notes for 0.24.0](../explanation/upgrades.md#notes-for-0240); batches came
with [0.25.0](../explanation/upgrades.md#notes-for-0250)).
