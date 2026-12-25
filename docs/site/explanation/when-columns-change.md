# When a table's columns change

A table's columns change when a write lets the table take the schema of its result:

- a SQL asset with `evolve_schema: true`, which replaces its table (the default) or appends to
  it ([Asset front-matter](../reference/asset-front-matter.md#change-a-tables-columns-on-purpose));
- a Python asset with `@asset(evolve_schema=True)`, which replaces its table on every run
  ([Python assets](../reference/python-assets.md#when-the-output-changes-shape));
- a query or an upload with `--evolve-schema`, or `client.tables.replace(..., evolve_schema=True)`
  in Python.

A history asset (`write: history`) adds a column its `SELECT` starts to return without any option,
and fills it in place in the versions that are current, so no versions are opened for it; it
cannot remove or retype one
([Adding a column](../reference/history.md#adding-a-column)).

Without that option a write whose result has other columns than the table fails and changes
nothing. The message names the next step the writer can take: a SQL asset is told to add
`evolve_schema: true` to its front matter, a Python asset that replaces its table to add
`evolve_schema=True` to its `@asset(...)`, and a query or an upload to pass `--evolve-schema`
(`evolve_schema=True` in Python). The change is declared in the asset's file, so it is reviewed
with the rest of the change in a pull request, and the first run after the deploy applies it. This page says what the table does with each kind of change, and what a removed column
means for everyone who reads the table.

## What the table does

Lakana compares the result's columns with the table's by name. Iceberg, the table format, gives
every column an id of its own, and Lakana reads the data by that id, never by the name.

| The result | The table afterwards |
|---|---|
| has a column the table lacks | The column is added. Rows written before read as NULL in it. |
| has a column in a wider type: `int` to `long`, `float` to `double`, a decimal with more digits at the same scale | The column widens and keeps its data. |
| has a column in a narrower type: `int` where the table has `long`, `float` where it has `double` | Nothing changes: the values are stored in the table's wider type. |
| has a column in a type that does not widen, such as `string` where the table has `long` | The column becomes a **new column** of the same name. Rows written before read as NULL in it, never as the old values. A row filter or column mask that uses the column refuses the reads it applies to until an administrator creates it again (below). |
| lacks a column the table has | The column is **removed** from the table. |
| has a column of another name | Lakana does not rename on its own: the old column is removed and a new one is added. |

A replace writes every row again, so its table holds only what the last run returned: "rows
written before" matters for an append, whose earlier rows stay.

A Python asset meets the narrower and wider types more often than SQL does. Polars makes whole
numbers `Int64` and fractions `Float64` unless the code says otherwise, so a table first written
from an `Int32` or a `Float32` column widens when a later run returns the defaults. Without
`evolve_schema` that later run fails, with `retyped id: int -> long` in the message.

## What a removed column means for readers

The column is gone from the table as everyone sees it now. Everything that names it fails, and
everything that reads all columns quietly gets one fewer.

- **A query that names it** fails:
  `Query failed: Binder Error: Referenced column "gone" not found in FROM clause!`.
  A `SELECT *` does not fail: it returns the columns the table has now.
- **A view that names it** fails the same way each time it is read, until its SQL is changed.
  A view on `SELECT *` shows the columns the table has now.
- **A downstream asset that names it** fails at its next run with the same error, and every asset
  after it in that run ends `upstream_failed`. A SQL asset on `SELECT *` loses the column from
  its own result; without `evolve_schema: true` it then fails with
  ``The result does not match <table>'s schema (dropped gone …). To let <table> take the new schema, add `evolve_schema: true` to the asset's front matter and deploy again (a column the result no longer has is then removed from the table); otherwise make its SELECT return the columns and types <table> has.``
  List the columns it needs instead of `*`, or let its table lose the column too with
  `evolve_schema: true`. Do not drop or rebuild its table to get past this: the new table has
  none of the old table's grants, row filters or column masks, and its readers would see every
  row and column until an administrator creates them again. `evolve_schema` keeps the table,
  with its grants, row filters and column masks. A Python asset gets its
  input without the column, and code that uses the column fails in the function.
- **A check whose SQL names it** errors, like any query that names it.
- **A row filter or a column mask on it** stops the reads of the people it applies to. See
  [Filters and dropped columns](../how-to/filter-rows.md#filters-and-dropped-columns) and the end
  of [When Lakana refuses](../how-to/mask-a-column.md#when-lakana-refuses) for masks.

## What a retyped column means for row filters and column masks

A column whose type changes in a way that does not widen is a new column under the old name. A row
filter or column mask that uses it was made for the old column, so a read of the table by the
people it applies to is refused, and nothing is shown: ``` `gold.payments` has a row filter or column mask on a column that was dropped or replaced (created for `amount`); an administrator creates it again for the column it is meant for, or revokes it ```.
An administrator creates the filter or mask again for the new column, then revokes the old one
([Filters and dropped columns](../how-to/filter-rows.md#filters-and-dropped-columns) has the
order). A widened column keeps
its policies: it is the same column. Before an asset with `evolve_schema` changes a column's type,
ask whoever manages the table's policies, so the reads do not stop by surprise.

Adding the column back does not bring its data back: it returns as a new column, empty in every row
written before.

## The run that changes a column says so

A run that removes a column, or replaces it with a new one by changing its type, says so on its task,
and checks the table's row filters and column masks at the write. The write itself goes through, and
reads under an affected policy stay refused, as described above.

Everyone who may see the run gets the same line, whether or not a policy uses the column:
``This run removed or retyped a column of the table. An administrator can see in this run what else that affects; if other people read this table, tell one.``
`lakana runs show RUN --env ENV` (and `lakana run`, when the run ends) prints it under the tasks,
after ``gold.payments warning:``. The SDK has it in `RunTask.schema_note`, the REST API in
`schema_note` on each task of `GET /api/v1/environments/{env}/runs/{id}`. Only an administrator may
learn that a table has a row filter or column mask (`lakana table show` shows none), so the line is
the same for a table with policies and one without. Nothing tells an administrator by itself: if
you see the line and other people read the table, tell an administrator, who then opens the run.

An administrator, someone who may manage policies, sees more under the same line: one paragraph per
row filter or column mask that uses the column, with its id, the column, and the next step: create
the policy again for the column it is meant for, then revoke the old one with the
`lakana row-filter revoke` or `lakana column-mask revoke` command it names, in that order
([Filters and dropped columns](../how-to/filter-rows.md#filters-and-dropped-columns)). The SDK and the REST API have these in
`policy_warnings`, which is empty for everyone else. Nobody sees a policy's expression or whom it
applies to here.

For a changed type, the task also names what other repositories use the column for: their
references, measures, checks, glossary terms and the assets that read it, as far as you may see
them. The SDK and the REST API have these in `impact_warnings`
([What a run that changes a column type tells you](../how-to/find-what-a-change-breaks.md#what-a-run-that-changes-a-column-type-tells-you)).

The write's `TABLE_WRITE` event in the audit log lists the policies in `broken_policies`: kind,
id, column and change (`removed` or `replaced`). Reading the audit log is for administrators and
reviewers.

A job with `notify:` sends a message: the event `columns_changed` for a run that succeeded, or a
line in its `failed` or `recovered` message. It names the table and says that an administrator can
see in `lakana runs show` what to check, never a policy or a column, and it is sent on every such run,
with or without a policy
([Get told when a job fails](../how-to/get-told-when-a-job-fails.md#when-a-message-is-sent)).

The line comes from the run whose write changed the column. A later run that leaves the columns as
they are does not repeat it, although the reads stay refused until the policy is created again. When
a failed check sets the write back and the table's schema before the write is current again, the
columns are the old ones and nothing needs creating again: the run then shows no line, no warning
and no notification line for that table ([Checks](../reference/checks.md)).

A write outside a run (`lakana query --evolve-schema`, an upload, or
`client.tables.replace(..., evolve_schema=True)`) has no run to show it: only its audit event lists
the policies. A schema change committed through the Iceberg REST catalog (for example PyIceberg's
`update_schema().delete_column(...)`) is checked the same way: the audit log gets a
`TABLE_SCHEMA_CHANGED` event with `broken_policies`, and when a Python task commits it with its own
token, its run shows the line as for a write. Outside a run, the audit event is the only place it
shows.

A deploy cannot warn ahead of time: the columns and types an asset returns are known only when the
run computes them.

## The old data is still in the old snapshots

Removing a column deletes no data. Every write leaves a **snapshot**, the state of the table it
wrote, and the snapshots from before the change still hold the column in their data files.

- Lakana's own queries always read the current snapshot. They cannot reach the old one: a query
  with `AT (...)` is refused.
- An engine that reads the table through Lakana's Iceberg REST catalog, with storage credentials
  of its own (the catalog hands out none), can read an older snapshot, with that snapshot's
  columns, as long as the table keeps it.
- A blocking check that fails after the run sets the table back to the snapshot before it, and the
  columns with it ([Checks](../reference/checks.md)).
- `lakana table maintain` removes snapshots older than seven days by default, but always keeps the
  last five. Only then are the removed column's values deleted from storage.

If a column was removed because its values must not be kept, removing it is not enough: its
values stay readable through the old snapshots until maintenance has removed them all.
