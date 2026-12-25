# Asset front-matter

The `/* lakana … */` block that starts an asset file: every key it takes and what a deploy
does with it. The layout of the files is in [Project layout](project-layout.md).

An optional `/* lakana … */` block, first in the file:

<!-- not tested: SQL is not parsed by the block checker; a test in `scripts/tests/test_docs_site.py` parses this header with the front-matter reader -->
```sql
/* lakana
label: Hourly weather
description: Cleaned hourly weather observations, nulls dropped.
owner: data-eng
tags: [weather, hourly]
write: append                 # replace | append | merge | history, see "Write modes" below
watermark: ts                 # append needs it; merge may have it
evolve_schema: false          # replace and append, see "Change a table's columns on purpose"
retries: 3                    # run policy, see lakana.yaml: "Retries and timeouts"
retry_delay: 1m
timeout: 5m
columns:
  station_id: WMO station identifier.   # short form: a description
  temp_c:                               # long form: a label, a description or both
    label: Temperature
    description: Air temperature in degrees Celsius.
*/
SELECT station_id, ts, temp_c FROM bronze.weather WHERE temp_c IS NOT NULL
```

`label` is a short name for people, one line of at most 100 characters; `description` and
`columns` describe the table and its columns. A column is a description alone (`station_id: WMO
station identifier.`) or a mapping with `label:`, `description:` or both. Write them in the
project's main language ([`main_language`](lakana-yaml.md#main_language-and-translations)). A deploy publishes the
labels and descriptions as the project's text, and a description set with `lakana table describe` wins over them and survives
every deploy; see [Describe a table](../how-to/describe-a-table.md). `lakana table show` shows them,
in the reader's language when the project [translates](translations.md) them.

A deploy refuses a bad text with its field and the next step:

| Text | Cause |
|---|---|
| `label: must not be empty`, `label: must be one line`, `label: must be at most 100 characters` | A bad table label; the same texts apply to `columns.store_id.label`. |
| ``columns: `store_id` must be a description or a mapping such as `{label: Store, description: The store that sold.}` `` | A column that is neither a string nor a mapping. |
| ``columns.store_id: needs `label:` or `description:`; write a description alone as a plain string`` | An empty mapping. |
| `columns.store_id.lable: Extra inputs are not permitted` | A misspelled key. |

An asset may call only the generator table functions `range`, `generate_series` and `unnest`,
which read no data and are not inputs; every other table function (`read_parquet`, `iceberg_scan`,
`glob`, `parquet_metadata`, `postgres_query`, anything unknown) fails the deploy with an issue at
`path:line` (the line where the SQL body starts). The next step is the one the message gives: for
a function that reads a file or a URL, or reads, runs statements in or attaches another
database, load the data into a table first
([Load data from a source](../how-to/load-data-from-a-source.md)) and read that table; for an
unknown name, check the spelling.

An asset is one `SELECT` (also with `WITH`, or a set operation such as `UNION`), or a `VALUES`
list such as `VALUES (1, 'a'), (2, 'b')`. A statement that changes data or the session (`INSERT`, `UPDATE`,
`DELETE`, `MERGE`, `COPY`, `CREATE`, `DROP`, `ATTACH`, `SET` and the like) fails the deploy
wherever it sits, also inside a CTE or a subquery, with ``A query reads data and cannot change
it: `DELETE` is not allowed, also not inside a CTE or subquery.`` A query may not call
`getvariable` either, and a `PIVOT` must list the values of its `ON` column
(`ON region IN ('eu', 'us')`).

Some keys exist only as arguments of a Python asset's `@asset(...)` decorator: `output`,
`keep_versions`, `decimals` and `connections`. In a SQL block each fails the deploy with
``` `connections` applies only to a Python asset, not to a SQL file; declare the asset in a `.py` file with `@asset(connections=["crm-db"])`, or remove `connections` from this block ```
(the key and the example change with the key). See [Python assets](python-assets.md).

Unknown keys are errors. YAML anchors, aliases, `<<` merge keys and duplicate keys are refused
(the error names the file and line); `evolve_schema` and `column_docs` must be real booleans, not
quoted strings or numbers. `evolve_schema` that changes a column's type (other than widening it)
makes the column a new one: the rows written before read as NULL in it, and the row filters and
column masks that use it must be created again, as reads under them are refused until then
([When a table's columns change](../explanation/when-columns-change.md)). The run that removes or
retypes a column says so in `lakana runs show`, where an administrator also sees which policies to
create again. Each block is at most 64 KiB, and it ends at the first `*/`, even
inside a string or scalar (when the leftover text then fails to parse, the error says so).
`materialize:` says what the asset is, and `write:` how a run changes it. `materialize: table` (the
default) makes it a table, written as its `write:` says (below); `materialize: view` makes it a
view, which takes no `write:`.

## Write modes

`write:` says what each run does to the asset's table. The same three modes, with the same rules,
are the `write=`, `key=` and `watermark=` arguments of a Python asset's `@asset(...)`, with one
difference: the platform filters a SQL asset's rows on the watermark, but not the rows a Python
function returns. A Python asset that appends must return only the rows past `ctx.watermark()`
(and `ctx.watermark(default=...)` gives the first run its start), see
[The asset's context](python-assets.md#the-assets-context).

| `write:` | What a run does | Needs |
|---|---|---|
| `replace` (the default) | Replaces every row of the table with what the `SELECT` returns. | no `watermark:` (a `key:` is allowed: it says which columns identify a row) |
| `append` | The first run creates the table with every row; each later run adds only the rows whose `watermark` column is above the highest value already in the table. | `watermark:` |
| `merge` | Matches the rows on `key:`: a row whose key the table has replaces that row, any other row is added. Nothing is deleted. With `watermark:`, a run reads only the rows above the highest value in the table. | `key:` (one or more columns); `watermark:` is optional |

Every first run creates the table, so the run's principal needs the right to create tables in the
asset's namespace (`CREATE_TABLE`), not only to write them. Without it the first run fails with a
message that names the right and the table; the next run works once you grant it, or create the
table yourself. A first run that returns no rows creates the table empty.

### `append`

<!-- source: docs/examples/write-modes/project/assets/silver/customer_changes.sql -->
```sql
/* lakana
description: Every change of a customer, oldest first; each run adds the new ones.
write: append
watermark: updated_at
*/
SELECT id, name, updated_at FROM bronze.customer_updates
```

The watermark must be a column of the result, of an integer, decimal, date or timestamp type; a
first run with another column fails before it creates anything. A row that arrives late, with a
value at or below the watermark, is not added. After Grace's name changed and Edsger arrived,
the second run added both rows and kept the first ones:

<!-- output: write-modes#appended -->
```text
┏━━━━┳━━━━━━━━━━━━━━┓
┃ id ┃ name         ┃
┡━━━━╇━━━━━━━━━━━━━━┩
│ 1  │ Ada          │
│ 2  │ Grace        │
│ 2  │ Grace Hopper │
│ 3  │ Edsger       │
└────┴──────────────┘
4 rows
```

An append can change the table's columns with `evolve_schema: true`, as a replace can; see
[Change a table's columns on purpose](#change-a-tables-columns-on-purpose).

### `merge`

<!-- source: docs/examples/write-modes/project/assets/silver/customers.sql -->
```sql
/* lakana
description: One row per customer, kept up to date.
write: merge
key: [id]
*/
SELECT id, name, updated_at FROM bronze.customer_updates
```

The same two runs leave one row per customer:

<!-- output: write-modes#merged -->
```text
┏━━━━┳━━━━━━━━━━━━━━┓
┃ id ┃ name         ┃
┡━━━━╇━━━━━━━━━━━━━━┩
│ 1  │ Ada          │
│ 2  │ Grace Hopper │
│ 3  │ Edsger       │
└────┴──────────────┘
3 rows
```

Each run commits one new snapshot, so a reader sees the table before or after the merge, never
half of it, and running the same merge again changes nothing. Every run checks the rows first,
the first one too: a run whose result has a null key, or a key in more than one row, fails and
writes nothing (``key `id` repeats in 2 rows of the asset's result; keep one row per key in its
SELECT, …``); make the `SELECT` return one row per key, for example with
`QUALIFY row_number() OVER (PARTITION BY id ORDER BY updated_at DESC) = 1`.
A key of several columns (`key: [id, region]`) takes at most 5,000 rows per run; on one column
there is no such cap. A merge holds its whole result in the worker's memory while it compares it
with the table (at most `LAKANA_QUERY_LIMITS__MAX_WRITE_ROWS` rows), so a large one counts against
the worker's memory limit (`LAKANA_WORKER__MEMORY_LIMIT`). The rows of the table that it matches
may take at most `LAKANA_RUN__MAX_HISTORY_OPEN_BYTES` (512 MiB by default). A merge compares the rows with the table's, so the run's principal needs
`READ_TABLE` on the table as well as the right to write it, and a merge is refused while a row
filter or column mask on the table applies to that principal. The details, the counts and the
audit event are in [Merging rows into a table](merge.md).

### `history`

Keeps every version of a dimension's or a feature table's rows: each run opens a version for a
new or changed key and closes the one it replaces, and Lakana adds `valid_from`, `valid_to`,
`is_current` and a surrogate key `<table>_key`. It needs `kind: dimension` or `kind: feature`
with `grain:` and `key:`; `valid_from:`
names the column a later version starts at, and `close_missing: true` closes the keys the
`SELECT` no longer returns. A key's first version starts at the earliest time,
0001-01-01T00:00:00Z, with or without `valid_from:`, so that every row that references the key
finds a version. See [Keeping the history of a dimension](history.md).

### `replace`

`replace` needs nothing more: leave `write:` out, or write `write: replace`.

### Change a table's columns on purpose

When the `SELECT` of an asset is to return other columns than its table has (to drop a column,
change a column's type, or rename one, which is a drop and an add), declare it in the asset's header with `evolve_schema: true` (a line of the block at the top of
this page). It works with `write: replace` (the default) and `write: append`.

The change is part of the asset's file, so it is reviewed in the pull request with the `SELECT`
that causes it; the first run after the deploy applies it. The table stays the same table, so its
grants, row filters and column masks stay. A column the result no longer has is removed from the
table, and every query, view and downstream asset that names it fails; a column whose type changes
in a way that does not widen becomes a new column. A row filter or column mask on a removed or
retyped column refuses the reads it applies to until an administrator creates it again for the
column it is meant for: the run names each such policy, with its id and the revoke command, for an
administrator. Ask whoever manages the table's policies before you deploy such a change. All of
it is in [When a table's columns change](../explanation/when-columns-change.md).

Without `evolve_schema: true`, a run whose result lost a column or changed a type fails and leaves
the table as it was: ``The result does not match silver.orders's schema (dropped region (string)). To let silver.orders take the new schema, add `evolve_schema: true` to the asset's front matter and deploy again (a column the result no longer has is then removed from the table); otherwise make its SELECT return the columns and types silver.orders has.``

A merge and a history write keep their table's columns and cannot take `evolve_schema`; a view
always has the columns its `SELECT` returns. A Python asset takes `evolve_schema=True` with
`write="replace"` only, and accepts `evolve_schema=False` with every `write` (see
[When the output changes shape](python-assets.md#when-the-output-changes-shape)).

### Rules

Each of these fails the deploy with an issue at the block's line:

| Issue | Cause |
|---|---|
| ``write: must be one of replace, append, merge, history; got 'upsert'`` | Another value. |
| ``` `write: append` needs `watermark:` — the column whose largest value the next run starts after ``` | `append` without `watermark:`. |
| ``` `write: merge` needs `key:` — the columns that identify a row ``` | `merge` without `key:`. |
| ``` `write: replace` takes no `watermark:`; to add only new rows use `write: append` ``` | `replace` with `watermark:`. |
| ``key column `id` is listed twice`` | A repeated key column. |
| ``` `materialize: view` cannot take `write:` ``` | A view with `write:`. |
| ``` `evolve_schema` works with `write: replace` (the default) and `write: append` only ``` | `evolve_schema` on a merge or a history asset. |
| ``` `materialize: view` cannot take `evolve_schema`; a view always has the columns its SELECT returns ``` | `evolve_schema` on a view. |
| ``` `write: history` keeps the versions of a dimension's or a feature table's rows; declare `kind: dimension` or `kind: feature`, with `grain:` and `key:` ``` | `history` on another kind. |
| ``` `write: history` takes no `watermark:`; its SELECT returns the current state of every row, and each run compares it with the open versions ``` | `history` with `watermark:`. |
| ``` `valid_from:` works with `write: history` only ``` (the same for `close_missing:`) | Either key on another write mode. |
| ``` `valid_from: customer_id` names a key column; name the column that says when the row's values took effect, or leave `valid_from:` out to use the run's start time ``` | `valid_from:` on a key column. |
| ``Column `changed_at` in `valid_from:` is not a column of `gold.dim_customer`'s SELECT; add it to the SELECT, or change `valid_from:`.`` | A `valid_from:` the `SELECT` does not return (when the `SELECT` spells it in another letter case, the message names that spelling). |
| ``Column `is_current` of `gold.dim_customer`'s SELECT has a name `write: history` adds itself (valid_from, valid_to, is_current, dim_customer_key); rename it in the SELECT, for example `AS source_is_current`.`` | A `SELECT` column named like an added column, in any letter case. |
| ``` `columns: is_current`: `write: history` adds this column and describes it itself; remove it from `columns:` ``` | A text for an added column. |
| ``` `columns: changed_at`: `changed_at` is the `valid_from:` column, which `write: history` does not store (its value becomes each version's `valid_from`, which Lakana describes itself); remove it from `columns:` ``` | A text for the `valid_from:` column. |
| ``` `references: changed_at`: `changed_at` is the `valid_from:` column, which `write: history` does not store (its value becomes each version's `valid_from`), so no check can read it; remove it from `references:` ``` | A reference on the `valid_from:` column. |
| ``materialize: `incremental` is no longer a value: `materialize` says what the asset is, `table` or `view`, and `write` says how a run changes a table. Write `write: append` and name the column with `watermark:` `` | The spelling of release 0.25 and earlier. |
| `` `incremental_key` is no longer a key of the front matter; write `write: append` and name the column with `watermark:` `` | The same, in its second key. |

### The removed spelling

`materialize: incremental` with `incremental_key:` was the older spelling of `write: append` with
`watermark:`. Both keys had two meanings, so release 0.26 refuses it, and a deploy changes nothing
until the two lines are rewritten:

<!-- output: write-modes#removed -->
```text
Queued dry run d67e91e7-124e-4b10-98c9-1eecad4d5104
Error: assets/silver/orders_log.sql:1: `incremental_key` is no longer a key of the front matter; write `write: append`
and name the column with `watermark:`
assets/silver/orders_log.sql:1: materialize: `incremental` is no longer a value: `materialize` says what the asset is,
`table` or `view`, and `write` says how a run changes a table. Write `write: append` and name the column with
`watermark:`
```

Rewriting them is not a change of the asset: the table keeps its rows, and the next run goes on
from the highest value in it.

A project version that uses `write: append` or `merge` needs workers of this release or later: a
worker of an earlier one refuses its manifest instead of running the asset as a replace.
A project version that uses `write: history` or a reference with `at:` needs workers of this
release or later in the same way (manifest version 12, or 13 when the project also has a
[`glossary/`](glossary.md) folder).

## Model fields: kind, grain, key and references

Seven keys say what the asset's table is, so that the people who read it, and the checks that
guard it, know what one row stands for and which tables it points at. A Python asset takes the
same names as arguments of `@asset(...)` ([Python assets](python-assets.md)). The keys of an
asset's block:

```yaml
kind: fact                            # fact | dimension | wide | staging | feature
grain: One row per store and calendar day.
key: [date, store_id]                 # one column may be written as a plain string
time: date                            # fact or feature only; optional on a fact
references:
  store_id: gold.dim_store            # short form: that table's single key column
  product_sku: gold.dim_product.sku   # long form: a column you name
  customer_id: {to: gold.dim_customer, at: ordered_at}   # a table that keeps history: the row's time
measures:                             # fact or wide only
  net_amount: {aggregation: sum, currency: EUR, label: Net revenue}
checks:
  key: block                          # block | warn | keep
  references: warn
```

| Key | What it says | Rules |
|---|---|---|
| `kind` | `fact`: events or measurements at a grain. `dimension`: the things facts refer to. `wide`: a denormalised table for consumption. `staging`: an intermediate step, not for consumers. `feature`: a gold table of values for a model, one row per entity and time (per entity and version when it keeps history). | One of the five. Without `kind`, no rule of the table below applies. |
| `grain` | One sentence saying what exactly one row stands for. It is for people. | One line, not empty, at most 300 characters. |
| `key` | The columns that identify one row; usually the grain written as columns. It is also the key `write: merge` matches rows on: there is one key, not a second one for merging. | Distinct, non-empty columns of the `SELECT`, at most 8 (a merge key too), or `none` where the kind allows it (below). Allowed with every write mode. For an event-time feature table the key is the entity (such as `customer_id`), and one row is the entity plus its `time:`. |
| `time` | The column from which each row's values hold: a feature table's event time, or a fact's time of each row. | A column of the `SELECT`, only with `kind: feature` or `kind: fact`. A feature table needs it, unless it keeps history; never in `key`, and never with `write: history` or `write: merge` for a feature table. |
| `references` | For each column, the table its values point at. A null in a reference column is allowed; a reference that is required is also in `key`. For a target that keeps history, the mapping `{to: <target>, at: <column>}`, where `at:` names this table's column that says when the row happened. | The column is a column of the `SELECT`; the target is checked as "References" below says. |
| `measures` | The measures of a fact or wide table: how each is aggregated and what its numbers are. | See [Measures](#measures). |
| `checks` | How the checks generated from `key`, `references` and `measures` fail: `block`, `warn` or `keep`, with the rules of a check's `on_failure` (`keep` never on a view, an append, a merge or a history table). | Only `key`, `references` and `measures`, and only for a field the asset declares. A deploy turns `key` into the checks `key_unique` and `key_not_null` (and `surrogate_key_unique` for a history table), each reference into `ref_<column>`, and `measures` into the check `measures`; they count toward the 50 checks of a table, a hand-written check of the same table may not use their names, and a referenced table the project builds is built first. See [Generated checks](checks.md#generated-checks). |

### Rules for each kind

| `kind` | Requires | Notes |
|---|---|---|
| `fact` | `grain` **and** `key` | A fact whose rows really have no unique set of columns (for example raw readings where identical rows are valid) declares `key: none` and says why in `grain`. |
| `dimension` | `grain` **and** a `key` | `key: none` is refused: a dimension without a key cannot be referenced. |
| `wide` | `grain` **and** `key` | `key: none` is allowed, as for a fact. |
| `staging` | nothing | It may still declare `key` and `references`; if it does, they are checked. |
| `feature` | `grain`, `key` **and** a time: `time:`, or `write: history` | The `key` names the entity the features describe (such as `customer_id`), never the time; `key: none` is refused. `time:` names the column from which each row's values hold; a table written with `write: history` has its versions' `valid_from` and `valid_to` instead, and takes no `time:`. An event-time feature table is written with `write: append` (with `watermark:`) or `write: replace`, never `write: merge`, which would overwrite its earlier values. |

`key: none` needs `kind: fact` or `kind: wide`, and a merge refuses it: there is nothing to merge
on.

### References

A reference names its target in one of two forms:

- **Short form**, `store_id: gold.dim_store`: the target's key column. The target must declare a
  key of exactly one column.
- **Long form**, `product_sku: gold.dim_product.sku`: the column you name. The target need not
  declare a key, and the column must be one of its columns when the deploy knows them.

A deploy resolves each target against the project first, then against the environment it deploys
to:

- **A table of the project.** Its block says its key and its columns.
- **A table another repository builds.** It counts once it exists in the environment and the
  deploying principal may read it (`READ_TABLE`); its key comes from that repository's current
  deploy. A table that does not exist yet, and one you may not read, get the same message, which
  says nothing else about the table: deploy the other repository first, or ask for `READ_TABLE`.
  When a run principal is bound to the repository in the environment
  (`lakana deployment set-run-as`), it must be able to read the target as well, since its runs
  read it; otherwise the deploy names the target and the run principal.
- **A table no project builds.** It declares no key, so it needs the long form.

A `fact`, `dimension`, `wide` or `feature` table may not reference a `staging` table: a model points at
modelled tables.

**A target that keeps history** (`write: history`) has several versions of each key. A reference
to it says which one each row means with the row's time: `customer_id: {to: gold.dim_customer,
at: ordered_at}`. The check `ref_customer_id` then proves that every row finds the version valid
at its `ordered_at` ([Keeping the history of a dimension](history.md#references-to-a-dimension-that-keeps-history)).
This holds for every kind that references such a table. `at:` names a column of the table that
references, never of the target; a history dimension that references another writes `at:
valid_from` (its own start, which it stores under that name), not the name of its `valid_from:`
column. The deploy refuses:

| Issue | Cause |
|---|---|
| ``` `gold.fact_orders` references `gold.dim_customer` (`customer_id`), which keeps the history of its rows (`write: history`); say which version each row means with the row's time: `customer_id: {to: gold.dim_customer, at: <column>}` ``` | A reference to a history table without `at:`. |
| ``` `at:` in reference `store_id` is for a target that keeps history (`write: history`), and `gold.dim_store` does not; remove `at:` ``` | `at:` on any other target. |
| ``Column `ordered_at` in `at:` of reference `customer_id` is not a column of `gold.fact_orders`'s SELECT; add it to the SELECT, or name another column.`` | An `at:` the `SELECT` does not return. |
| ``Column `valid_from` in `at:` of reference `customer_id` is not a column of `gold.fact_orders`'s SELECT: `at:` names the column of `gold.fact_orders` that says when each of its rows happened, not the target's `valid_from`; name that column, and add it to the SELECT if it is missing.`` | `at: valid_from` on a table that has no such column. |
| ``Column `changed_at` in `at:` of reference `region_id` is `gold.dim_store`'s `valid_from:` column, which `write: history` stores as `valid_from`; write `at: valid_from`.`` | A history dimension whose `at:` names its own `valid_from:` column. |
| ``` `at:` of reference `customer_id` must not be empty; name the column that says when each row happened ``` | `at: ""`. |
| ``reference `customer_id` is a mapping without `at:`; write the target as a plain string, or add `at:` `` | `{to: …}` alone. |
| ``reference `customer_id` takes `to:` (the target) and `at:` (the row's time column), such as `{to: gold.dim_customer, at: ordered_at}` `` | A mapping with another key, or without `to:`. |

A namespace may have several levels, so `a.b.c` can read two ways: as the table `a.b.c`, or as the
column `c` of the table `a.b`. When only one of them is a table, that one is meant. When both are,
the deploy refuses the reference unless it knows that `a.b` has no column `c`; rename one of the
two tables.

A `SELECT *` or a Python asset has no columns at deploy, so its key, reference and measure
columns are checked when it runs. Column types are checked only then, for every asset: a key column
may not be `float` or `double`, a reference column must have its target column's type, where only
`int` and `long` match each other, and a measure column must have a type its aggregation allows
([Measures](#measures)). A problem makes the generated check `errored`; the texts and what to
do about each are in [Before a generated check counts](checks.md#before-a-generated-check-counts).

### Measures

A measure is metadata: Lakana computes nothing from it. Only a `fact` or a `wide` table declares
measures. A key column is not a measure. Metrics that span tables or time windows belong in a SQL
asset. [Declare the measures](../how-to/declare-a-tables-model.md#declare-the-measures) walks
through one.

```yaml
measures:
  net_amount:
    aggregation: sum
    currency: EUR
    label: Net revenue
    description: Revenue after discounts, before tax.
  quantity:
    aggregation: sum
    unit: count
  unit_price:
    aggregation: avg
    currency: EUR
  stock_level:
    aggregation: sum
    additivity: semi
    not_over: date              # one column may be written as a plain string
    unit: count
```

In a Python asset, the same mapping goes in `@asset(measures={...})`. Each key is a column of the
asset's output; its value is a mapping with these keys:

| Key | Required | Meaning |
|---|---|---|
| `aggregation` | yes | The default aggregation: `sum`, `count`, `min`, `max`, `avg`, `count_distinct`, or `none` for a value that is never aggregated. |
| `additivity` | no | `additive` (sums over every dimension), `semi` (sums over some, not over the columns in `not_over`), `non` (never summed). Left out, it follows from the aggregation (below). |
| `not_over` | with `semi` only | The columns of the table the measure must not be summed over, usually a date. One or more distinct columns; a single column may be written as a plain string. |
| `currency` | one of `currency` or `unit` | An ISO 4217 code in capitals. |
| `unit` | one of `currency` or `unit` | One of the units below. |
| `label` | no | A short name for people, in the main language. One line, at most 100 characters. |
| `description` | no | What the measure means, in the main language. At most 4,000 characters. |

A table declares at most 100 measures.

Aggregation and additivity agree:

| `aggregation` | allowed `additivity` | default when left out |
|---|---|---|
| `sum`, `count` | `additive`, `semi` | `additive` |
| `min`, `max`, `avg`, `count_distinct`, `none` | `non` | `non` |

`semi` is always written out, and always comes with `not_over`.

**Units.** `count`, `percent`, `ratio`, `millisecond`, `second`, `minute`, `hour`, `day`, `byte`,
`gram`, `kilogram`, `tonne`, `metre`, `kilometre`, `litre`, `kilowatt_hour` and `degree_celsius`.
`percent` is 0 to 100, `ratio` is 0 to 1. Even a count has a unit (`unit: count`). Money has a
`currency:` instead; a measure takes exactly one of the two. To have a unit added, open an issue.

**Currencies.** Any current ISO 4217 code except XTS and XXX, in capitals. Codes withdrawn since
1999 that historic data still carries are accepted too: the euro's predecessors (such as DEM),
and BGN, HRK, ANG, SLL, ZWL, CUC, VEF, MRO, STD, BYR, LTL, LVL, EEK, SKK, CYP, MTL, SIT, ROL, TRL,
GHC, ZMK, TMM, AZM and VEB. A table of 2015 sales in lev still says `BGN`.

The deploy checks the measure and `not_over` columns of an explicit `SELECT`. Whether a measure's
type suits its aggregation is checked when the table is written (see
[Generated checks](checks.md#generated-checks)): `sum` and `avg` need a number; `min` and `max`
take a number, a date or a timestamp; `count`, `count_distinct` and `none` take any type.

**Where they show.** `lakana table show` lists them in its Model block, one line each
(`  net_amount: sum, additive, EUR — Net revenue`, or for `semi`
`  stock_level: sum, semi-additive (not over date), count`). `lakana --output json table show`,
`model.measures` in the table's REST body and `client.tables.get(env, name).model.measures` in the
SDK carry every field, including the description and the id
`<namespace>.<table>/measure_<column>`. [Search](search.md) finds a column by its measure's label
and description. Anyone who may read the table sees all of its measures, also on a masked column.

### Errors

Each of these fails the deploy with an issue at the block's line:

| Issue | Cause |
|---|---|
| ``kind: must be one of fact, dimension, wide, staging, feature; got 'cube'`` | Another kind. |
| ``grain: must not be empty: say in one sentence what one row is``, ``grain: must be one line``, ``grain: must be at most 300 characters`` | A grain that is empty, of several lines or too long. |
| ``Asset `gold.fact_orders` is a fact and needs `grain:`: say in one sentence what one row is.`` | A `fact`, `dimension`, `wide` or `feature` table without `grain`. |
| ``Asset `gold.fact_orders` is a fact and needs `key:`: list the columns that identify one row (usually the grain's columns), or write `key: none` and say in `grain` why no columns are unique.`` | A `fact` or `wide` table without `key`. |
| ``Asset `gold.dim_customer` is a dimension and needs `key:`; `key: none` is not allowed for a dimension, because nothing could refer to it.`` | A dimension without a key, or with `key: none`. |
| ``` `key: none` is for a fact or a wide table whose rows no columns identify; declare `kind: fact` or `kind: wide`, or remove `key: none` ``` | `key: none` on another kind than a feature table, or without `kind`. |
| ``Asset `gold.customer_features` is a feature table and needs its time: `time: <column>` names the column from which each row's values hold, or `write: history` keeps versions whose `valid_from` and `valid_to` are the time.`` | A feature table with neither `time:` nor `write: history`. |
| ``Asset `gold.customer_features` is a feature table and needs `key:`, the columns that name the entity each value is about (such as `customer_id`).`` | A feature table without `key`. |
| ``Asset `gold.customer_features` is a feature table and needs `key:`, the columns that name the entity each value is about (such as `customer_id`); `key: none` is not allowed for a feature table.`` | A feature table with `key: none`. |
| ``` `time:` is for a feature table or a fact; declare `kind: feature` or `kind: fact`, or remove `time:` ``` | `time:` on another kind, or without `kind`. |
| ``` `time:` says from when a feature row's values hold; with `write: history` the versions' `valid_from` and `valid_to` say that. Remove `time:`. ``` | A feature table with `time:` and `write: history`. |
| ``` `time:` column `event_time` is also in `key:`; for a feature table `key:` names the entity alone (such as `customer_id`) and `time:` the moment. Remove `event_time` from `key:`. ``` | A feature table whose `time:` column is in its key. |
| ``` `write: merge` merges on `key:` alone, which would overwrite a feature table's earlier values; use `write: append` with `watermark: event_time`, or `write: replace` ``` | A feature table with `time:` and `write: merge`. |
| ``time: time must not be empty; name the column that says from when each row's values hold``, ``time: time must not contain a control, format or surrogate character or a line separator`` | An empty `time:`, or one with a line break, a control character or a bidirectional control. |
| ``` `write: merge` needs key columns; `key: none` says that no columns identify a row, so there is nothing to merge on ``` | `write: merge` with `key: none`. |
| ``a key has at most 8 columns, and `key:` lists 9; shorten it to the columns that identify one row`` | A key of more than 8 columns, a merge key's included. List only the columns that identify one row. |
| ``a key column must not be empty; write the name of a column of the asset`` | `key: ""` or an empty name in the list. |
| ``Key column `id` is not a column of `gold.fact_orders`'s SELECT; add it to the SELECT, or change `key:`.`` | A key column the `SELECT` does not return. |
| ``Time column `event_time` is not a column of `gold.customer_features`'s SELECT; add it to the SELECT, or change `time:`.`` | A `time:` column an explicit `SELECT` does not return (a `SELECT *` or a Python asset is checked at the run). |
| ``Reference column `store_id` is not a column of `gold.fact_orders`'s SELECT; add it to the SELECT, or remove the reference.`` | A reference column the `SELECT` does not return. |
| ``references: reference `store_id: dim_store`: … Write `ns.table` or `ns.table.column`.`` | A target that is not a table name. |
| ``references: reference `store_id` names a target that must not contain a control, format or surrogate character or a line separator`` | A target with a line break, a control character or a bidirectional control. |
| ``references: a reference column must not be empty`` | A reference whose column is `""`. |
| ``Reference target `gold.dim_store` does not exist in environment `prod`, or you may not read it; build it first, or ask for READ_TABLE on it.`` | The target is neither in the project nor a table of the environment that you may read. |
| ``Reference `customer_id: gold.dim_customer`: `gold.dim_customer` declares no key. Declare `key:` in its asset, or name the column: `customer_id: gold.dim_customer.<column>`.`` | The short form, for a target without a key (`key: none` too). |
| ``Reference `store_id: gold.dim_store`: `gold.dim_store` has a key of 2 columns; name the column: `store_id: gold.dim_store.<column>`.`` | The short form, for a target with a key of several columns. |
| ``Reference `store_id: gold.dim_store.nope`: `gold.dim_store` has no column `nope`; name one of its columns, or use the short form to point at its key.`` | The long form names a column the target does not have. |
| ``Reference target `dim.store` cannot be read by `svc-etl`, the run principal bound to this repository in `prod`, so its runs could not check it; grant it READ_TABLE on `dim.store`, or bind another run principal with `lakana deployment set-run-as`.`` | You may read the target, but the run principal bound to the repository may not. |
| ``` `gold.fact_orders` (a fact) references `staging.orders_clean`, a staging table; point it at a modelled table. ``` | A `fact`, `dimension`, `wide` or `feature` table references a `staging` table. |
| ``Reference `store_id: a.b.store_id`: `a.b.store_id` is a table, and so is `a.b`, which has a column `store_id`; rename one of them so that the reference names one thing.`` | A target that reads two ways (above). When the deploy does not know the columns of `a.b`, the message says ``which would read `store_id` as its column``. |
| ``Reference `model_id: models.churn`: `models.churn` is an artifact, not a table, so no column can point at it; point the reference at a table.`` | The target is an artifact, of the project or of the environment. |
| ``Reference `store_id: gold.dim_store` is too long to store: the column `…` has 1025 bytes, and each of the column, the target table, the target column and the `at:` column may have at most 1024 bytes; shorten that name.`` | A reference column, its target table's dotted name, its target column or its `at:` column is longer than 1024 bytes in UTF-8. Shorten the name the message points at. |
| ``` cycle: gold.a -> gold.b -> gold.a (a reference in `references:` counts as a dependency: the target is built first); remove one of the references, or check it with a hand-written check under `checks/` ``` | Two assets of the project reference each other, directly or through others. A target the project builds is built before the table that references it, so such references cannot all hold; remove one of them. |
| ``A check named `key_unique` is generated for `gold.fact_orders`; rename `checks/gold/fact_orders/key_unique.sql`.`` | A hand-written check of a table has the name of a check that table's header generates (`key_unique`, `key_not_null`, `surrogate_key_unique`, `ref_<column>`, `measures`, and `health_<signal>` or `health_<signal>__<column>` for a `block` entry of `health:`). Rename the file. |
| ``` `checks: key: keep` cannot be used on `gold.fact_orders`: it is written with `write: merge`, … Use `checks: key: block`: … ``` | `keep` for a generated check of a view, an append, a merge or a history table, as for a hand-written check's `on_failure`. |
| ``checks: takes only key, references and measures``, ``checks: key must be block, keep or warn`` | Another check family or failure mode. |
| ``` `checks: key` sets how the key checks fail, but the asset declares no `key:`; declare `key:`, or remove `checks: key` ``` | A `checks` family for a field the asset does not declare (`references` likewise). |
| ``measures: `net_amount` must be a mapping such as `{aggregation: sum, currency: EUR}``` | A measure written as a string or a list. |
| ``measures: a measure column must not be empty`` | A measure whose column is `""`. |
| ``measures: a measure column must not contain a control, format or surrogate character or a line separator`` | An unsafe column name. |
| ``measures: measure column `a/b` cannot name its id `measure_a/b`: …`` | A column whose id would not be a valid path component. |
| ``measures: measure column `…` has 1100 bytes; a measure column may have at most 1024 bytes`` | A measure column longer than 1024 bytes in UTF-8. The message shows its first 100 characters. |
| ``measures: at most 100 measures per table, and `measures:` lists 120; keep the ones people aggregate, and describe the others in `columns:``` | More than 100 measures. |
| ``measures: measure `stock_level` names itself in `not_over`; list the other columns it must not be summed over, such as a date`` | `not_over` contains the measure itself. |
| ``measures.net_amount: needs `aggregation:`: one of sum, count, min, max, avg, count_distinct or none (none for a value that is never aggregated)`` | No `aggregation`. |
| ``measures.net_amount.aggregation: must be one of sum, count, min, max, avg, count_distinct, none; got 'total'`` | Another aggregation. |
| ``measures.net_amount.additivity: must be one of additive, semi, non; got 'full'`` | Another additivity. |
| ``measures.unit_price: `aggregation: avg` does not add values up, so `additivity` must be `non`; leave `additivity:` out, or change `aggregation:``` | `min`, `max`, `avg`, `count_distinct` or `none` with `additive` or `semi`. |
| ``measures.net_amount: `aggregation: sum` adds values up, so `additivity` must be `additive` or `semi`; for a value that is never summed, use `aggregation: avg`, `min`, `max` or `none``` | `sum` or `count` with `non`. |
| ``measures.stock_level: `additivity: semi` needs `not_over:`: the columns the measure must not be summed over, such as the date of a balance`` | `semi` without `not_over`. |
| ``measures.net_amount: `not_over:` is only for `additivity: semi`; remove `not_over:`, or declare `additivity: semi``` | `not_over` without `semi`. |
| ``measures.stock_level.not_over: a column must not be empty; write the name of a column of the asset``, ``… column `date` is listed twice``, ``… a column must not contain a control, …`` | A `not_over` column that is empty, repeated or unsafe. |
| ``measures.stock_level.not_over: must be a column name or a list of column names`` | A `not_over` that is a number, or a list holding something other than names. Left empty (`not_over:` with no value), it means no columns. |
| ``measures.quantity: needs `unit:` or `currency:`: `currency:` for money (an ISO 4217 code such as EUR), `unit:` for anything else (for a number of things, `unit: count`)`` | Neither `unit` nor `currency`. |
| ``measures.net_amount: takes `unit:` or `currency:`, not both; money has a currency, every other value a unit`` | Both `unit` and `currency`. |
| ``measures.weight.unit: must be one of count, percent, ratio, millisecond, second, minute, hour, day, byte, gram, kilogram, tonne, metre, kilometre, litre, kilowatt_hour, degree_celsius; got 'kg'. For money use `currency:`; to have a unit added, open an issue`` | A unit that is not in the list. |
| ``measures.net_amount.currency: must be an ISO 4217 currency code in capitals, such as EUR, USD or CHF; got 'eur'`` | A currency that is not an ISO 4217 code, lower case included. |
| ``measures.net_amount.label: must not be empty``, ``… must be one line``, ``… must be at most 100 characters`` | A label that is empty, of several lines or too long. |
| ``measures.net_amount.description: must not be empty``, ``… must be at most 4000 characters`` | A description that is empty or too long. |
| ``measures.net_amount.unitt: Extra inputs are not permitted`` | An unknown key in a measure. |
| ``Asset `gold.dim_store` is a dimension and declares `measures:`; measures belong on a fact or wide table. Move them to the fact or wide table that holds these values, or remove `measures:`.`` | `measures` on a dimension (a staging table likewise). |
| ``Asset `gold.sales` declares `measures:` but no `kind:`; measures belong on a fact or wide table. Declare `kind: fact` or `kind: wide`, or remove `measures:`.`` | `measures` without `kind`. |
| ``Measure `order_id` is a key column of `gold.fact_orders`; a key identifies a row and is not a value to aggregate. Remove it from `measures:`.`` | A measure that is a key column. A reference column may be a measure. |
| ``Measure column `net_amount` is not a column of `gold.fact_sales`'s SELECT; add it to the SELECT, or remove it from `measures:`.`` | A measure column the `SELECT` does not return. |
| ``Column `date` in `not_over` of measure `stock_level` is not a column of `gold.fact_stock`'s SELECT; add it to the SELECT, or change `not_over:`.`` | A `not_over` column the `SELECT` does not return. |
| ``` `checks: measures` sets how the measure checks fail, but the asset declares no `measures:`; declare `measures:`, or remove `checks: measures` ``` | A `checks: measures` for an asset without `measures`. |

The deploy's error is shown to everyone who may read the environment, not only to you, except
for the lines withheld from them. A YAML refusal of the `/* lakana */` header that may quote a
table's or model's name (a repeated key, or a value refused for its tag, at or below a key that is
not one word) is shown only to you; see [Pointers](models.md#pointers) for what "one word" means. The issues
from ``Reference `…`: `gold.dim_store` declares no key`` down to the one about a reference too
long to store say something about a target you may read: that it exists, its kind, its key or its
columns, or what the run principal may read of it. Anyone else who reads the deploy
(`lakana deploys show`, `lakana deploys list`) and may not read that target sees the line
``Reference target `gold.dim_store` does not exist in environment `prod`, or you may not read it; …``
in its place, as for a missing target. The same holds for a line that says an object outside the
project is an artifact (`table 'NAME' not found` in its place) or that the asset's name is taken by
an existing object (left out). When every line is replaced this way, such a reader is told
``This deploy failed because of objects you may not read, so its error is not shown to you. …``.
You, the deployer, and readers of the objects see the whole text. A deploy that failed before this
release keeps its text as it was stored.

A project version in which an asset declares a model field (`key:` alone counts, so every project
with a `write: merge` asset) has manifest version 9, one in which an asset declares `measures:`
version 10, and one that declares `main_language`, a label or a
[translation](translations.md) version 11, one that uses `write: history` or a reference with `at:` version 12, one with a
[`glossary/`](glossary.md) folder version 13, one in which a table declares [`health:`](table-health.md#effects-warn-block-off) version 14, one in which an asset declares `kind: feature` or `time:` version 15, one in which a Python asset reads an input in batches or yields its result ([Batches](python-assets.md#batches)) version 16, and one in which an asset declares [`drift:`](#drift-what-a-tables-columns-hold) version 17. Each needs workers of the release that introduced it or later: a worker of an earlier
one refuses its manifest. A deploy's changes list a table whose `kind`, `grain`, `time`,
`references`, `checks`, or the `key` of an asset that does not merge, changed as `model_changed`;
the key of a merge stays a change of how the table is written.

## Health: what the table's signals do

`health:` chooses, per [table health signal](table-health.md#effects-warn-block-off), whether a
firing signal warns (the default), blocks the write or is off. The decorator takes the same as
`health=`.

<!-- source: docs/examples/notice-a-broken-pipeline/project/assets/silver/orders.sql -->
```sql
/* lakana
health: {schema: block}
*/
SELECT id, region FROM bronze.orders
```

`health: off` turns every signal off, and `health: {volume: block, range: off}` mixes effects.
`null_rate` and `range` may name single columns, which must be columns the `SELECT` returns. A view takes no `health:`. The texts of a refusal are in
[Table health](table-health.md#effects-warn-block-off); [Notice a broken pipeline](../how-to/notice-a-broken-pipeline.md) walks through the header above, the failed run and the way out.

## Drift: what a table's columns hold

`drift:` asks Lakana to profile the columns a table's writes add and to tell when what they hold
moves away from before: a signal `drift` per column, next to the
[health signals](table-health.md#drift). It is off until an asset names its columns:

<!-- source: docs/examples/notice-a-broken-pipeline/project/assets/silver/payments.sql -->
```sql
/* lakana
drift: {columns: [amount]}
*/
SELECT id, amount FROM bronze.payments
```

`columns:` is a list of the columns the `SELECT` returns, or `all` for the first 200. The other
keys are optional: `reference: previous` (the default) or a UTC time that has passed, such as
`2026-11-01T00:00:00Z`, `threshold: 0.2` (the PSI from which a column fires, 0.05 to 2.0) and
`every: 1h` (the least time between two profiles, `1h` to `30d`). `drift: off` means none. A view,
an artifact and a model take no `drift:`, and `drift` is not a key of `health:`. The decorator
takes the same as `drift=`. What a profile holds, the measure, the states and the texts of a
refusal are in [Table health](table-health.md#drift);
[Notice a broken pipeline](../how-to/notice-a-broken-pipeline.md#notice-a-change-in-what-a-column-holds)
walks through an alert.

