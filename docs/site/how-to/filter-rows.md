# Show some people only some rows

After this guide a table shows only the rows that meet a condition to the people you choose, and
everyone else still sees every row. You also know how to list and remove a filter, and what
Lakana refuses when you create one. You need a table (see "Create the table first" below, and
[Getting started](../tutorials/getting-started.md)), a principal or a group to filter for, and an
administrator's profile: creating, listing and removing filters needs the `MANAGE_POLICY` action,
which only the `ADMIN` role includes, and creating one also needs `READ_TABLE` on the table so
that Lakana can check its columns.

A **row filter** says: when this principal (or anyone in this group) reads this table, they get
only the rows for which this condition is true. The data in storage does not change. The filter is
applied inside every query the person runs, so a join, a view, a `SELECT *` and a write into another
table all see only the filtered rows. The other table does not get the filter: whoever may read it
sees every row it holds ([A policy stays on its table](../reference/access-file.md#a-policy-stays-on-its-table)).
It is the same idea as a [column mask](mask-a-column.md), for
rows instead of values, and it has the same limits.

## Create the table first

A filter names columns of the table, so Lakana checks them when you create it, and the table must
have them. Create the table with its columns, then its filters and masks, and only then write
data or give anyone `READ_TABLE`:

<!-- source: docs/examples/filter-rows/run.sh#table -->
```bash
lakana table create gold.customers --column id:long --column region:string --column tier:string
```

The order matters for safety. A grant on the environment or the namespace covers a table the
moment it exists, so rows written before the filter exists can be read unfiltered by everyone
that grant reaches. A table that already holds data works the same way; the filter applies from
its creation on.

## Add a filter

Name the table as `namespace.table`, the person or group, and the condition:

<!-- source: docs/examples/filter-rows/run.sh#create -->
```bash
lakana row-filter create gold.customers --principal alice --expression "region = 'EU'"
lakana row-filter create gold.customers --group sales_us --expression "region = 'US' AND NOT (tier = 'vip')"
```

Pass exactly one of `--principal` and `--group`; the principal or group must exist. The condition
is a small SQL expression. It may use:

- literals, comparisons (`=`, `<>`, `<`, `<=`, `>`, `>=`) and `AND`, `OR`, `NOT`;
- the **bare** names of the table's columns: write `region`, never `customers.region` or
  `t.region`. A field of a struct column (`address.country`) is not supported, but a filter on
  another column works on a table that has a struct column, and the struct comes back whole;
- `current_user()` and `has_group('name')`;
- a date or a timestamp written as a typed literal: `DATE '2026-01-01'`, `TIMESTAMP '2026-01-01 00:00:00'`
  (a fraction of a second may follow the seconds). Lakana checks the text when you create the filter,
  so a text that is not a date is refused then and not on every row.

Everything else is refused when you create the filter, for example `IN (...)`, `LIKE`, a function
call and a subquery. A condition on a column that holds `NULL` is not true for that row, so the row
is hidden. The condition is kept as written and may be at most 100,000 characters
(`LAKANA_QUERY_LIMITS__MAX_STATEMENT_CHARS`).

Each column the condition reads must exist in the table now. Lakana compares names without regard
to letter case, as the query does, so `REGION = 'EU'` is accepted for a column called `region`. A
condition that reads no column (`has_group('staff')`) is not checked against the table.

## List and remove filters

<!-- source: docs/examples/filter-rows/run.sh#list -->
```bash
lakana row-filter list --principal alice
```

`list` takes `--principal`, `--group` or `--env` to narrow the list, and without them lists every
filter; it shows the id of each filter, which `revoke` needs. The `expression` is shown with the column names the table has now:
after a column was renamed, a filter on it is listed under the new name. The `bound` column says whether the
filter follows its columns through such a rename: `yes` for every filter you create now. `no` marks a filter from before
release 0.22 that came back with a restored table (`lakana table undrop`, `lakana env restore`): it
does not follow its columns, and every read of the people it applies to is refused as unreadable.
Create the filter again for the column it is meant for, then revoke the old one.

`$ROW_FILTER_ID` is the id that `list` printed:

<!-- source: docs/examples/filter-rows/run.sh#revoke -->
```bash
lakana row-filter revoke "$ROW_FILTER_ID" --yes
```

If the filter applies to you, only an administrator may revoke it: you get `403` with the code
`policy_applies_to_you` ([the rule](../reference/access.md#what-only-an-administrator-may-do-whatever-else-you-hold)).

Revoking is the only way to change a filter: to change a condition, create the new filter and
revoke the old one. When several filters apply to one person, a row must pass all of them. The same
commands are `client.row_filters.create(...)`, `.list(...)` and `.revoke(...)` in the Python SDK
(each filter has `bound`, and the name of who it is for in `principal` or `group`; each is `None`
from a server before this release) and `/api/v1/row-filters` in the REST API, which lists them
100 at a time ([Paging](../reference/lists.md#paging); the SDK's `list` reads every page).

## In the web interface

**Settings → Access → Row filters & masks** lists every row filter and every column mask, for
whoever holds `MANAGE_POLICY` on the instance (the `ADMIN` role holds it). Filter the lists by
environment, by table (written `namespace.table`, such as `gold.station_ranking`) and by who; a
policy manager who may read no environment types the environment's name instead of choosing it.
Once an environment is chosen, the table filter suggests, as you type, the tables there that you
may read: part of a table's name finds the tables whose name contains it, and a namespace and a
dot (`gold.` or `gold.sta`) looks in that namespace and the ones beneath it; choosing one applies
it. Each row names who the filter is for, its table (a link to the table's Access tab), the
expression and when it was made. **Add filter or mask** asks for the table, who it is for and the
expression; once you choose the environment, the **Table** field suggests, as you type, the tables
there whose name contains what you typed and that you may read, and choosing one fills in its
namespace too (a table you may not read is never suggested; the server still checks the name you
send). An administrator also gets suggestions in the **Name** of who it is for, and in the Who
filter's name: the people and service accounts, or the groups, whose name contains what you
typed. A policy manager who is not an administrator may not list principals or groups, so these
fields suggest nothing to them and take the name as typed.
**Delete** says who then sees more. Both ask for a passkey touch first, like the other changes of
access.
Someone who signs in through the organisation's identity provider confirms there instead, then
presses the action again
([single sign-on](bring-your-team-onto-single-sign-on.md#what-linking-changes-for-a-person)). The
server checks the expression as it does for `lakana row-filter create`, and its reason for a refusal
shows in the form, with what you typed kept. A filter in an environment an access file manages is
marked **⌂ Git** and cannot be changed there: change the file instead ([Keep access in a reviewed
file](keep-access-in-a-reviewed-file.md)). The table's own Access tab shows its filters and masks
too, and links to the place.

## An expression must not fail on any stored value

A filter runs on every stored value, also on the ones it hides. If it needs to convert a value, for
example because it compares a text column with a number, it fails on the first value that cannot be
converted, and then **every query the filter covers fails**. So Lakana checks the types of the
condition against the table's columns, as they are now, when you create the filter, and refuses a
condition that would need a conversion. The columns it checks are the ones of the schema the filter
records (see [After a rename](#after-a-rename)).

**Which tables get this check:** Iceberg tables (the ones Lakana writes) and external tables of
Parquet files, whose schema is stored with the file. An external table of CSV or JSON files has no
stored schema: Lakana only guesses the types from one sample file, and the query engine reads its
own, so a check against the guess would be wrong. A filter on such a table is checked against the
allowed SQL subset only, as before, and nothing guarantees that its comparisons cannot fail; write
`'007'` for a column of text that looks like a number, and check the values. The same holds for the
columns of a Parquet table whose type is not supported yet (unsigned integers, nested types):
filter on another column, or on an Iceberg table made with `lakana sql ... --into`.
A filter or mask on a CSV or JSON table may not compare with a moment written as
`TIMESTAMPTZ '...'`: the engine reads the file's timestamps and dates without a time zone, in the
host's, so the comparison would keep other rows on another host. Such a filter is refused when you
create it; load the file into a table (`lakana load`) and filter there, or compare a column of the
file with text or a number.

A Parquet timestamp is read as a `timestamp` whatever its stored precision (seconds,
milliseconds or microseconds), so `ts > TIMESTAMP '2026-01-01 00:00:00'` works on it. A
**nanosecond** timestamp (pandas and pyarrow write these by default) can only be compared with a
date or timestamp from `1677-09-21 00:12:43.145225` to `2262-04-11 23:47:16.854775`, the range
the nanosecond type holds; a literal outside it is refused with that range. It cannot be compared
with a date column or a microsecond timestamp column. A timestamp with a time zone (any
precision) compares only with another such column or with a moment written with its offset from
UTC (see the next section).

This is refused (the exit code is 8):

<!-- output -->
```text
Error: 'region = 5' is not a valid filter expression: `region` is text; compare it with '5', not 5.
```

and `region = '5'` is accepted.

Lakana accepts a comparison only when the query engine's implicit conversion of the two sides
cannot fail on any stored value. What it refuses, each with a message that names the column, both
types and what to write:

- A comparison (`=`, `<>`, `<`, `<=`, `>`, `>=`) whose two sides are not of one kind: a text
  column against a number (`region = 5`), a number column against text (`id = 'x'`), two columns of
  different types (`region = id`), a boolean against a number, a date against text.
- A number column against a number that does not fit its type exactly:
  - an integer column (`int`, `long`) takes a whole number written in plain digits, within the
    type's range (`id = 5`, not `id = 1.5`, `id = 1e3` or a number too large for `int`);
  - a `decimal(p,s)` column takes at most `s` decimal places and `p - s` digits before the point,
    written without an exponent (`amount = 1.5` on `decimal(10,2)`, not `amount = 1.234`);
  - a `float` or `double` column takes any finite number within the type's range.
- Two number columns of different kinds. Integer columns compare with integer columns, `float` and
  `double` columns with each other, and two `decimal` columns only when they have the same
  precision and scale. An integer against a `decimal` or a `double` column, and two different
  decimals, are refused, because the engine would convert one of them and that conversion can fail.
- A `timestamptz` column against anything but another `timestamptz` column or a moment written
  with its offset from UTC (`TIMESTAMPTZ '2026-01-01 00:00:00+00:00'`). The read does not fix a
  time zone, so a date or timestamp literal would select different rows on different hosts.
- A comparison with `NULL` (`region = NULL`): it never matches a row and would hide every row.
  `IS NULL` is not supported yet.
- A column or value that is not boolean used as a condition, on its own or beside `AND`, `OR` or
  `NOT`: `region`, `NOT region`, `region AND id > 1`, `1`.
- A minus sign in front of anything but a number such as `-5` (`-id` can overflow).
- A column whose type Lakana cannot compare (a struct, a list, a map).

What stays accepted:

- A number column against a number it holds exactly (`id = 5`, `amount > 1.5`, `score < 2.5`), and
  columns of one kind (`id = small_id`, `score = ratio` for two float columns).
- Text against text, and `current_user()` against a text column.
- A date or a timestamp against a typed literal.
- A date against a timestamp (`born < seen`). A date outside the timestamp range (after 10 January
  294247 or before 22 December 290309 BC, as in a corrupt row) never fails a read: where it cannot
  be converted to a timestamp, the comparison counts as unknown and the row is hidden.
  A typed literal is checked when you create the filter and must be written exactly
  `DATE 'YYYY-MM-DD'` or `TIMESTAMP 'YYYY-MM-DD HH:MM:SS'` (with an optional fraction). The engine
  also reads `DATETIME '...'` and `TIMESTAMP WITHOUT TIME ZONE '...'` as a timestamp.
- A `timestamptz` column against another `timestamptz` column, or against a moment written with
  its offset from UTC (below).
- `TRUE`, `FALSE`, a boolean column on its own, and `has_group('name')`.

**A `timestamptz` column** (a timestamp with a time zone) is compared with a moment that carries
its offset from UTC, written exactly `TIMESTAMPTZ 'YYYY-MM-DD HH:MM:SS+HH:MM'` (an optional fraction
of up to six digits after the seconds, and a minus sign for an offset west of UTC):
`seen >= TIMESTAMPTZ '2026-01-01 00:00:00+00:00'` keeps the rows from midnight UTC on 1 January
2026. `TIMESTAMPTZ '2026-01-01 01:00:00+01:00'` is the same moment, written in Berlin's winter
offset. Because the offset is part of the value, the filter keeps the same rows on every host,
whatever time zone the query engine runs in, on an Iceberg table and on a Parquet table whose
column has a time zone. (A CSV or JSON table takes no such moment, see above.) On a Parquet column
of nanosecond precision the moment must lie from `1677-09-21 00:12:43.145225` to
`2262-04-11 23:47:16.854775` UTC, the range that precision holds. The offset follows the seconds without a space and
lies from `-12:00` to `+14:00`. A moment without an offset, a zone name (`UTC`,
`Europe/Berlin`), `Z` and a space before the offset are refused when you create the filter: the
engine would read the first in the host's time zone and fails on the others. `TIMESTAMP WITH TIME
ZONE '...'` is the same literal. A date or timestamp literal against a `timestamptz` column, and a
moment with an offset against a `date` or `timestamp` column, stay refused.

A date column is compared with `DATE '2026-01-01'`, a timestamp column with
`TIMESTAMP '2026-01-01 00:00:00'`, a `timestamptz` column with
`TIMESTAMPTZ '2026-01-01 00:00:00+00:00'`; text such as `'2026-01-01'` against a date column is refused,
because the engine would have to convert it. Lakana cannot convert for you (`CAST`, `try_cast` and `TRY` are refused; the typed
literals above are the exception, also when written as `CAST('...' AS DATE)`). If a comparison needs the value in another type, store the column in that type,
or add a column of that type and filter on that one.

If you change a column's type later (for example `decimal(10,2)` to `decimal(38,2)`), a filter made
earlier is not checked again; read it against the new type.

A filter that already exists is **not** checked again when you upgrade. To find one that compares
across types, list the filters (`lakana row-filter list`) and read the `expression` of each against
the table's columns; the upgrade notes say what to look for. To change an expression, revoke it and
create the new one.

When a stored value still makes a filter fail, everyone it applies to gets this message, and the
query engine's text is not shown:

<!-- output -->
```text
The query failed on a value it could not convert or compute, under a row filter or column mask on `gold.customers`; the value is not shown. Check the casts and functions in the query. If it has none that could fail, a row filter or column mask on the table compares a value with one of another type: ask an administrator to check it.
```

The same message appears when a person's own query fails on a value of a table under a filter or
mask. In their own query, `try_cast`, `try_strptime` and `TRY(...)` return
`NULL` instead of failing.

A mistake in the SQL itself, such as a misspelt column or an unknown function, shows the
database's own error with its hint, as on any other table. Lakana finds it by binding the query
again, without running it, against the columns the person can see and with no filter or mask; if
the query binds, the fixed message stands. The query is not bound, and keeps the fixed message,
when it reads a view, a CSV or JSON table, or a column whose mask is not type-checked or has no
cast.

## When Lakana refuses

Lakana checks a filter when you create it, so a mistake is an error now and not a failure of
someone's query later. The messages are the ones the commands print; the exit code is in brackets.

| You see | Why and what to do |
|---|---|
| `'t.region = 'EU'' is not a valid filter expression: the column 't.region' is written with a qualifier. Write the bare column name, 'region'; a row filter always reads the table it is set on.` (8) | A column name in a filter has a dot in front of it (`t.region`, `read_parquet.region`, `customers.region`). Write `region`. |
| `'address.country = 'DE'' is not a valid filter expression: 'address.country' reads a field of the column 'address', and a row filter does not support struct fields. Use a column of the table as a whole.` (8) | The first part of the dotted name is a column of the table, so it is a field of a struct column. Filter on a column as a whole. |
| `Table 'gold.customers' in environment 'dev' has no column 'regoin', which the row filter reads. Its columns are: id, region. Check the spelling.` (8) | The filter reads a column the table does not have. Pick one of the columns listed. If the table has no columns yet, the message says `The table has no recorded columns.` |
| `Table 'gold.customers' has no schema recorded yet, so its columns cannot be checked. Create the table with its columns first (lakana table create NAMESPACE.TABLE --column NAME:TYPE), then create the row filter, then grant READ_TABLE or write data.` (7) | Lakana has no schema for the table: it was dropped or replaced while you created the filter. Create the table with its columns first, then the filter, then write data, as at the top of this page. |
| `The columns of table 'gold.customers' could not be read; the server's log has the cause. Create the row filter again when the table is readable.` (7) | Storage or the table's metadata could not be read. Ask the person who runs the instance to look at the server's log, then try again. |
| `You need READ_TABLE on 'gold.customers' so that the column can be checked.` (5) | To check the columns, Lakana reads the table's columns with your rights. Ask for `READ_TABLE` on the table. |
| `'sha256(a)' is not a valid filter expression: ...` (8) | The condition uses something outside the list above. |
| `'region = 5' is not a valid filter expression: `region` is text; compare it with '5', not 5.` (8) | A comparison puts a text against a number, or two columns of different types. Write the value in the column's own type, as the message says. |
| `'region' is not a valid filter expression: `region` is text, not boolean; a condition is needed here. ...` (8) | A column that is not boolean stands where a condition is needed. Compare it with a value. |
| `'born = DATE '2026-13-01'' is not a valid expression: '2026-13-01' is not a date. Write DATE 'YYYY-MM-DD', ...` (8) | A typed date or timestamp literal that is not one. Write `DATE '2026-01-01'` or `TIMESTAMP '2026-01-01 00:00:00'`. |
| `'seen >= TIMESTAMPTZ '2026-01-01 00:00:00 UTC'' is not a valid expression: '2026-01-01 00:00:00 UTC' is not a moment with its offset from UTC. Write TIMESTAMPTZ 'YYYY-MM-DD HH:MM:SS+HH:MM', ...` (8) | A moment for a `timestamptz` column without an exact offset. Write the offset right after the seconds: `TIMESTAMPTZ '2026-01-01 00:00:00+00:00'`. |
| `'seen > TIMESTAMP '2026-01-01 00:00:00'' is not a valid filter expression: `seen` is timestamptz; the read does not fix a time zone, ...` (8) | A `timestamptz` column compared with a date or timestamp. Write the moment with its offset, as above. |
| `The policy names column 'Mass', and the table has the columns 'MASS' and 'Maß', which Lakana cannot tell apart for a policy. Ask the owner of the table to rename one of them, then create the policy again.` (8) | Two columns of the table differ only in case. Lakana will not guess which one the filter means. Have the owner rename one of them, then create the filter again. |
| `A row filter or column mask stored on this table could not be read. Ask an administrator to correct or remove it.` | Shown to whoever queries the table. A stored policy row can no longer be read, so the query is refused rather than run without it. An administrator finds it with `lakana row-filter list`, revokes it and creates it again. |
| `Pass exactly one of --principal or --group` (2) | Name one person or one group, not both and not neither. |
| `No principal named 'nobody'.` (6) | The principal does not exist. Create it first, or fix the spelling. A group says `No group named '...'.` |
| `No table 'nope' in 'dev'/gold.` (6) | The table does not exist in that environment. Check the name and `--env`. |
| `'bob' may not MANAGE_POLICY this.` (5) | Your profile is not an administrator's. Ask one to create the filter. |
| `'gold.names' is a view; row filters and column masks apply to tables. Attach them to the view's base tables.` (8) | A view has no data of its own: filter the table the view reads. |
| `'gold.churn' is an artifact; row filters and column masks cannot be attached to an artifact. Whoever may read an artifact reads all of it.` (8) | A filter cannot cover a file. |
| `The row-filter expression is 100001 characters long; the most Lakana accepts is 100000 (LAKANA_QUERY_LIMITS__MAX_STATEMENT_CHARS). ...` (8) | The condition is far longer than a filter needs. Shorten it. |

## Columns of a table made outside Lakana

Lakana's own writers make flat tables, but a table made by other tools can have a struct column
or a column whose type was widened. A filter names top-level columns only:

- **A struct column.** A filter on another column (`region = 'EU'`) works as on any table, and
  the struct column is returned whole. A filter that names a field of it (`address.country`) is
  refused, as the table above shows. To hide a struct column from someone, use a
  [column mask](mask-a-column.md) on the column as a whole.
- **A float column that was widened to double.** Rows written before the widening hold 32-bit
  values and rows written after hold 64-bit ones, so `1.1` is not the same number in both: read
  as a double, the old `1.1` is `1.100000023841858`. An equality with a decimal literal
  (`price = 1.1`) therefore matches only the rows written after the widening, and its negation
  (`price <> 1.1`) shows the old ones. Always write a range (`price > 1.09 AND price < 1.11`)
  in a filter. A query can also use a rounded value (`round(price, 2) = 1.1`). Both match the
  rows of old and new files alike, in either order.

## When a table's schema changes

Lakana reads an Iceberg table's data files by the field id of each column, as the Iceberg
specification requires, so a filter keeps working after the schema changes:

- **An added column** reads as NULL in the rows written before it was added. A filter on it
  (`tier = 'gold'`) passes none of those rows; `tier IS NULL` passes all of them.
- **A renamed column** keeps its data under the new name, in old and new files alike, and the
  filter follows the rename (see [After a rename](#after-a-rename)).
- **A column dropped and added again** under the same name is a new column. The rows written
  before read as NULL, never as the old column's values. A write with `evolve_schema` that
  changes a column's type (other than widening it) does the same.
- **A widened column** (`int` to `long`, `float` to `double`) reads in its new type. A float
  column needs a range in a filter, as said above.

A field inside a struct, list or map column is read by name. After such a field was renamed, or
dropped and added again, every read of the table fails with ``'gold.customers' cannot be read:
the field `town` of its column `address` was renamed, ...`` until its owner writes all of its rows
again (an overwrite). Nothing is shown in the meantime.

Such a field may have a name with a character that some writers replace in data files, such as the
hyphen in `my-city`, a special digit (`co₂`) or an emoji. Lakana matches it by its field id and
shows it under its own name. When it
cannot (a file without field ids, one name for two fields, or a name in a file that is neither the
field's own nor the one a writer makes of it), reads of the table fail with a message that says so.

To match such names, Lakana opens every data file of the table once, at most 2,000 for one query.
What it found out about a complete manifest is kept, so a table with more files becomes readable
when the query is run again. A table with **more than 2,000 data files in one manifest** stays
refused, also when the field has been renamed since. Write all of its rows again into fewer files
(an overwrite).

Lakana cannot write such a name everywhere. A merge into a table that an Iceberg client made is
refused with ``Nothing was written: the values of the field `my-city` inside column `c` would be
lost. ...`` when the field is in the key of a map to plain values, or in a map inside a map or a
list. Rename it, for example to `my_city`. Such a merge is also refused while the rows it copies
are in data files with an earlier name of the field. A merge that copies rows does not know what
they hold, so it is refused also when the column is NULL in every row. To find the names out, the
merge opens the data files of the table, at most 2,000, and does not remember them. Into a table
with more files it stays refused, also when you run it again. Write all rows of the table again into
fewer files, with an Iceberg client other than pyiceberg.

A raw-zone (external) table has no field ids: its files are read by column name. When some of its
files lack a column it declares, a read under a row filter of that table fails with
``The data files of `TABLE` do not all have the column `COLUMN` ...``, and nothing is shown
unfiltered. A column mask whose expression reads the column fails too, with a message that
depends on the order of the files; a constant mask works. Write the files again so that every
file has the column.

A column of a type Lakana cannot read yet (nanosecond timestamps, `unknown`, and the geospatial
types of Iceberg format version 3) makes every read of the table fail with ``'gold.events' has the
column 'x' of type timestamp_ns, which Lakana cannot read yet. Ask the owner of the table to store
the column as another type.`` The whole table is refused, also by a query that does not name the
column, so that nothing is hidden without a word. The owner stores the column as a type Lakana
reads (a microsecond timestamp, for example) and writes the table's rows again.

## Filters and dropped columns

A filter is bound to its columns themselves, not to their names: when you create it, Lakana records
the Iceberg field id of every column it reads. When one of those columns is dropped, dropped and
added again under the same name (a new column), or replaced by a write with `evolve_schema` that
changes its type (not a widening, such as `int` to `long`), the filter has no column left to test.
A read of the table by the filtered person is then refused, and nothing is shown:

<!-- output -->
```text
`gold.customers` has a row filter or column mask on a column that was dropped or replaced (created for `region`); an administrator creates it again for the column it is meant for, or revokes it
```

An administrator creates the filter again for the column it is meant for, then revokes the old
one, in that order: until the new one exists, revoking the old one lets the person read every row.
If the filter is no longer needed, revoking it is enough. The run whose write removed or retyped
the column shows you, as an administrator, the filter's id, its column and the revoke command;
other readers of the run see only that the table's columns changed
([The run that changes a column says so](../explanation/when-columns-change.md#the-run-that-changes-a-column-says-so)).
The rows written before a column was replaced read as NULL in that column.

### After a rename

A filter follows its column through a rename: `region = 'EU'` keeps testing the same column after
`region` is renamed to `area`, and a column renamed *onto* the name `region` is not the filter's.
Nothing needs to be done, and `lakana row-filter list` shows the expression with the column's
name of today. A rename that is undone leaves the filter as it was.

A filter on a raw-zone (external) table stays bound to the column's name, as its files are read by
name.

A filter from before release 0.22 that came back with a restored table is not bound to its columns.
Every read of the people it applies to is then refused with `A row filter or column mask stored on
this table could not be read ...`. Create the filter again for the column it is meant for, then
revoke the old one; do not revoke the old one first, or the person sees every row
until the new one exists.
