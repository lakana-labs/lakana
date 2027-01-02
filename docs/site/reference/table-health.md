# Table health

What Lakana tells you about the state of a table without reading its rows: when it was last
written, how big it is, when it was last maintained, how its checks stand, who reads it, and what
its recent snapshots say, and what to do when they say something is wrong. The numbers of the current snapshot are in `lakana table show`; the rest
is in `lakana table health`.

## The numbers of the current snapshot

`GET .../tables/{name}` and the table list return these fields next to the existing ones. They come
from the summary of the table's current snapshot, which the server has already loaded, so they cost
no storage read. A field the summary does not state is `null`; so are all four for a table with no
snapshot yet, a view, an external table and an artifact.

| Field | Type | Meaning |
|---|---|---|
| `last_write_at` | time or `null` | When the current snapshot was committed (UTC). A snapshot with which Lakana only rewrote the table's files (`lakana.compaction` in [Stored names](stored-names.md)) does not count: the time is that of the last snapshot before it that changed rows. |
| `row_count` | integer or `null` | Rows in the table now (the summary's `total-records`). |
| `size_bytes` | integer or `null` | Size of the table's data files (`total-files-size`). |
| `file_count` | integer or `null` | Number of data files (`total-data-files`). |

The summary is written by whoever committed the snapshot. A value that is not a whole number of 0 or
more is shown as `null`, not guessed.

## The health of a table

`GET /api/v1/environments/{env}/namespaces/{path}/tables/{name}/health?days=N&readers=false` needs
`READ_TABLE` on the table, as the other table routes do; a caller without it gets `403`, a table
that does not exist `404`. `readers=false` leaves the readers out (`readers` is `null`, even for an
administrator): no names are looked up and no `ACTIVITY_VIEWED` event is written. Leave it out of
the request, or send `readers=true`, for the readers; the parameter exists for the table page's Overview, which does not need them.

| Field | Type | Meaning |
|---|---|---|
| `days` | integer | The window `readers` covers. |
| `last_maintenance` | object or `null` | The last maintenance that changed the table; `null` if there is none. |
| `last_compaction` | object or `null` | The last compaction, also one that found nothing to merge; `null` if there is none. |
| `checks` | list | The newest result of each check of the table, by check name. Empty if it has none. |
| `readers` | list or `null` | Who read the table in the window; `null` if you may not see the table's grants, or if you asked for `readers=false`. |

### `last_maintenance`

It is the newest maintenance run of the table, by the time it ended, that was not a dry run, did not
end on a conflict (nothing was applied) and did not fail. A run that ran past
`LAKANA_RUN__MAINTENANCE_TIMEOUT` and stopped at a safe point counts: it removed what its report says.
Nothing is stored apart from the run itself, so it is as old as the run record.

| Field | Type | Meaning |
|---|---|---|
| `run_id` | id | The query run that did it. |
| `finished_at` | time | When it ended. |
| `status` | `complete` or `stopped` | `stopped` means it ran past its time limit; running maintenance again continues where it stopped. |
| `snapshots_expired` | integer | Snapshots it expired. |
| `files_deleted` | integer | Orphaned files it deleted. |
| `bytes_deleted` | integer | Their total size. |
| `tags_removed` | integer | Tags of failed checks it removed. |

A compaction is not maintenance in this sense: it has its own entry.

### `last_compaction`

It is the newest [compaction](../how-to/merge-small-files.md) of the table, by the time it ended, that was not a dry run. One
that merged nothing counts too. A run whose worker was lost does not: the audit log has its steps.

| Field | Type | Meaning |
|---|---|---|
| `run_id` | id | The query run that did it. |
| `finished_at` | time | When it ended. |
| `status` | `complete`, `gave_way`, `stopped` or `failed` | `gave_way`: something else that writes to the table came first; run it again later. `stopped`: it ran past its time limit, and running it again goes on. `failed`: an error ended it, and the finished query says which. What was merged before that stays in each case. |
| `files_before` | integer | Small files it replaced. |
| `files_after` | integer | Files that took their place. |
| `bytes_before` | integer | The size of the small files. |
| `bytes_after` | integer | The size of the files that took their place. |
| `note` | text or `null` | Why it did nothing or left files as they were. |

### `checks`

Each entry is the most recent result of one check, whichever run it was in. A check whose result
was removed with its run is not listed. The result of a generated reference check (`ref_<column>`)
whose target you may not read is not listed either; `hidden_checks` counts those, and
`lakana table health` says `1 check of a reference to a table you cannot read is not shown.`

| Field | Type | Meaning |
|---|---|---|
| `name`, `check` | text | `table/check` and the check's short name. |
| `run_id` | id | The run the result belongs to. |
| `outcome` | text | `passed`, `failed`, `warned` or `errored`. |
| `on_failure` | text | `block`, `keep` or `warn`. |
| `failing_rows` | integer or `null` | The count of rows that are wrong, when the check ran. |
| `error` | text or `null` | Why the check could not run. |
| `rollback_outcome` | text or `null` | What the rollback after a failed blocking check did. |
| `kept` | boolean | The check failed or errored and its `keep` setting left the data in the table. |
| `not_published` | boolean | The rollback left the table not published. |
| `finished_at` | time | When the check ended. |
| `generated` | boolean | The check was generated from the asset's header (`key:`, `references:`); see [Generated checks](checks.md#generated-checks). |

The marks are the ones the check history shows: `failed (kept)`, `not published`, and
`(generated)` after the name of a generated check. The data of a
check is a count, never a row.

### `readers`

Each entry is a principal that ran a query that read the table, over the last `days` UTC days (today
and the days before it).

| Field | Type | Meaning |
|---|---|---|
| `principal` | text | The principal's name. |
| `read_count` | integer | How many of its queries that succeeded named the table. |
| `last_read_at` | time | When the last of them completed. |

The list is ordered by `read_count`, most first, then by name.

**What counts as a read.** A query that succeeded adds one read, for its principal and the day it
completed, to each table or view its text names, however often it names it. It is counted in the
same transaction that completes the query, so a query that failed or was cancelled counts nothing.
The queries a run makes for you, such as a task's write and the count of a check, count as the run's
principal. A name that matches no table counts nothing.

**Python tasks.** A Python task reads each of its inputs through the query API, so those reads
count like any query's, under the run's principal.

**Gap.** A query that reads through a view counts on the
view only, not on the tables the view reads, so a table that people read only through views shows no
readers either.

**Who sees it.** The list shows who is using which data, so it is shown only to a caller who may see the table's grants: the
`ADMIN` role at instance scope, the same rule as the grants listing. For anyone else `readers` is
`null`; that is not an error, and the rest of the health is returned. An empty list means nobody read
the table in the window.

Who read a table is for the administrator; that it was read is for everyone who may read the table.
`GET .../tables/{name}` and the catalog list show `last_read_at` (when a succeeded query last
read it) and `readers_7d` (how many principals read it in the last 7 UTC days, today included) to
anyone who may read the table, never a name, and seeing them writes no audit event.

### How long reads are kept

| Setting | Default | Meaning |
|---|---|---|
| `LAKANA_TABLE_READS__KEEP_DAYS` | `90` | How many UTC days of reads are kept, today included (1 or more). A sweep that runs with the other sweeps (`LAKANA_RUN__SWEEP_INTERVAL`) deletes older counts. |
| `LAKANA_TABLE_READS__DEFAULT_DAYS` | `30` | The window `readers` covers when the request names none (1 or more, and not above the kept period). |

The server and the worker both read them; set them in the shared environment (see
[Deploy with Docker Compose](../how-to/deploy-with-compose.md#settings)). The server stops at start
with a message that names the setting if the default window is above the kept period.

`?days=` takes a whole number from 1 to the kept period. A number outside it is refused with `422`;
the message gives the range and names `LAKANA_TABLE_READS__KEEP_DAYS`. Lowering the kept period
deletes the older counts at the next sweep; raising it does not bring back counts already deleted.

## The health in one word

The table list and `GET .../tables/{name}` show a table's health as one word, `health_summary`: the
worst thing that is wrong with it, and `others`, how many other findings it leaves out (the list
shows `Check failed (+2)`). `state` is `failing` (red), `warning` (amber), `healthy` or
`not_judged`. These are all the words, worst first:

| # | `item` | Text | `state` |
|---|---|---|---|
| 1 | `blocked_late` | Blocked: late | `failing` |
| 2 | `blocked_rows_dropped` | Blocked: rows dropped | `failing` |
| 3 | `blocked_rows_rose` | Blocked: rows rose | `failing` |
| 4 | `blocked_nulls_changed` | Blocked: nulls changed | `failing` |
| 5 | `blocked_out_of_range` | Blocked: out of range | `failing` |
| 6 | `blocked_schema_changed` | Blocked: schema changed | `failing` |
| 7 | `check_failed` | Check failed | `failing` |
| 8 | `check_errored` | Check could not run | `failing` |
| 9 | `late` | Late | `warning` |
| 10 | `rows_dropped` | Rows dropped | `warning` |
| 11 | `rows_rose` | Rows rose | `warning` |
| 12 | `nulls_changed` | Nulls changed | `warning` |
| 13 | `out_of_range` | Out of range | `warning` |
| 14 | `schema_changed` | Schema changed | `warning` |
| 15 | `needs_a_look` | Needs a look | `warning` |
| 15 | `check_warned` | Check warned | `warning` |
| 16 | `healthy` | Healthy | `healthy` |
| 17 | `not_judged` | Not judged | `not_judged` |

A signal that fired with the effect `block` gives its `Blocked:` word, one with `warn` the plain
word. A fired [`drift`](#drift) gives `Needs a look`, which ranks with `Check warned`: of two such
findings, the one shown is the first that was found. A table is `Healthy` only with evidence: a check that passed or a signal that is within its
band. A table with neither, and every view, external table and artifact, is `Not judged`. Sorting
the [table list](table-list.md#the-sorts) by `health` puts the table with the worst stored word
first. The stored word leaves out the reference checks below, so a table whose word you see is
worse because of one can sit among better words; the word shown is always yours. A reference check
that passed is evidence too, for a reader who may see it: a table whose only evidence it is shows
`Healthy` to that reader and `Not judged` to anyone else.

A check that a model table generates for a reference to another table is counted only for a reader
who may read that other table; to anyone else it does not exist.

## Signals

Every snapshot Lakana commits (a run, an append, a merge, a history write, a REST write) records
what it says about the table, from its summary and the column metrics Iceberg already holds. No
row is read. Signals are recorded when a commit adds a snapshot and makes it current: a commit that
moves `main` to a snapshot that already exists (a fast-forward of a branch, say) adds no snapshot
and records none. A table with signals shows them in `lakana table health`; a table whose first
write has not happened since signals were introduced shows none. Views, external tables and
artifacts have no signals.

When a failed check sets a table back, the signals of the snapshots it set back are no longer the
table's data: they neither show as its current state nor count towards the usual band. The history
keeps them, marked `set_back` (`(set back)` after the state in `lakana table health --signals`), so
the firing that made a blocking signal set the table back stays there to look at, as long as the
other signals are kept. A first build that is left not published
keeps no signals: nobody may read its data.

| Signal | Observed per snapshot | Fires when |
|---|---|---|
| `freshness` | time since the last snapshot that added data, checked hourly | it is longer than the schedule of the job that builds the table allows, or than its own history |
| `volume` | rows added by the snapshot and the table's total | the rows added fall outside the usual band |
| `null_rate` (per column) | null count divided by value count | the rate falls outside the usual band |
| `range` (per column) | lower and upper bound of the column | a bound lies beyond the learned minimum or maximum by more than the band |
| `schema` | the column list and types | a column is added, dropped or retyped |
| `drift` (per column) | the profile of the rows the snapshot added, for a table that opts in | the profile moved away from its reference; see [Drift](#drift) |

**The band.** Over the table's last 30 snapshots, the median plus and minus 4 times the median
absolute deviation, widened by a floor so that small or very steady tables do not alert on noise:
at least 10 rows and 10 % for `volume`, 2 percentage points for `null_rate`, and for `range`, on
each side, 1 % of the learned span (for integers and other numbers, of the larger of the span and the bounds'
magnitude) and at least one unit: 1 for integers, 1 day for dates, 1 hour for timestamps, none for
other numbers. No signal but `schema` fires before the table has 8 snapshots.

**The `volume` band follows the day of the week.** Many tables load fewer rows at weekends:
orders, sales, visits. So a commit's rows are compared with the loads of the same weekday, once
the last 8 weeks hold at least 4 of them: a Saturday with the Saturdays before it, a Monday with
the Mondays. The band is centred on the median of those loads. Its half-width is the widest of
4 times their median absolute deviation, 10 rows, 10 % of that median, and 4 times the pooled
spread of the week: how far each load of the last 8 weeks lies from the median of its own
weekday, taken over every weekday with at least 4 loads. A few loads of one weekday can happen to
lie close together; the pooled spread keeps the band as wide as loads really vary, so a steady
weekday does not alert on ordinary noise. Until there are 4 such loads (in the
first weeks of a daily table, or on a table loaded on that weekday only now and then), the
commit is compared with the band of the last 30 loads, whatever their weekday. Either way the
table needs 8 loads in all before `volume` can fire. A table without a weekly rhythm is judged
the same way; its weekdays simply look alike. `band.basis` says which band judged a commit:
`weekday` (with `band.weekday`, such as `saturday`) or `all`, and the alert of a weekday band
names the day, as in `usually 450–550 on Saturdays`. A band recorded by an earlier version has
no `basis`: it was the band of all loads. There is no setting: it is always on.

A lasting change in a table's volume (a new source, a load that now runs twice as often) keeps
`volume` firing until the band has learned the new level: about three weeks for a daily table,
since each weekday needs its own new loads. If the change is expected, set `health: {volume: off}`
(or `warn`, if it blocks) in the asset header for that time.

The weekday is taken in the time zone of the job that writes the table, the `timezone:` of its
schedule (see [lakana.yaml](lakana-yaml.md)), so a job that runs at 01:00 in Berlin loads
"Monday" all year, whatever the date in UTC. A table that no deployed job builds, or whose
building jobs have different zones, takes the weekday in UTC; a building job without a schedule
counts as UTC. A load counts by the time Lakana recorded its commit.

**States.** `ok`: inside the band. `fired`: outside it (`alert` says how). `no_history`: fewer than
8 snapshots, so there is no band yet. `no_metrics`: nothing can be said, and the observation never
guesses; `observed.reason` tells why (`not_recorded`: Iceberg did not record the column's metrics,
`no_rows`, `unreadable`: the added files' manifests could not be read, or were too many or too
slow to read within the limits below, `not_finite`: a number too large to judge, `error`). Metrics
that are damaged count as `not_recorded`.

**Limits per commit.** Signals are computed for the first 200 top-level columns, from at most
2,000 added files, within 5 seconds. Columns past the 200th record nothing. A commit over the file
or time limit records `no_metrics` with reason `unreadable` for `null_rate` and `range`; it never
fails the write.

**With `null_rate` and `range` both `off`.** When both are `off` for the table and no column has
its own entry of either that is not `off` (`health: off` included), a commit does not read the
added files' column metrics at all. Each commit that adds data then records exactly one `off` row
for `null_rate` and one for `range`, without a column, whatever it added; a column's own `off`
entry adds no row of its own. `volume` and `schema` are judged as before.

### What `observed` and `band` hold

| Signal | `observed` | `band` |
|---|---|---|
| `volume` | `added`, `total`, and `loaded` `false` for a delete-only commit | `low`, `high`, `median`, `basis` (`weekday` or `all`), and `weekday` (`monday` to `sunday`) when `basis` is `weekday` |
| `null_rate` | `nulls`, `values`, `rate` | `low`, `high`, `median` |
| `range` | `lower`, `upper`, `kind` | `min`, `max` (learned), `low`, `high` (the limits) |
| `schema` | `columns`, `added`, `dropped`, `retyped` | none |
| `no_metrics` (any) | `reason` | none |

`kind` of a `range` is `integer`, `number`, `date` (bounds as days since 1970-01-01) or
`timestamp` (bounds as microseconds since 1970-01-01 UTC).

### Fields of a signal

| Field | Type | Meaning |
|---|---|---|
| `id` | UUID | The observation. |
| `signal`, `column` | text, text or `null` | Which signal, and the column for `null_rate`, `range` and `drift`. |
| `state` | text | One of the states above. |
| `effect` | text | The effect that applied; `warn` by default. |
| `snapshot_id` | text or `null` | The snapshot observed. |
| `observed_at` | time | When it was recorded (UTC). |
| `observed`, `band` | object or `null` | As in the table above; `null` when hidden. |
| `alert` | text or `null` | The text of the newest firing (in `health`) or of this observation (in the history); `null` when it did not fire or its values are hidden. |
| `values_hidden` | boolean | `true` when `observed`, `band` and `alert` were left out for you. |
| `last_fired_at` | time or `null` | In `health` only: when this signal and column last fired. |
| `set_back` | boolean | `true` when a failed check set the observed snapshot back; such a row shows only in the history. |

`GET .../tables/{name}/health` returns the current state of each signal in `signals`: the newest
observation of each signal and column.

### Who sees what

The signal routes need `READ_TABLE`, like the rest of the health, and a missing right is `403`.
Numbers can reveal values, so they are left out where a policy applies to you. `values_hidden`
then tells you, per column, that values are hidden for you because a column mask or row filter
applies to you (the missing values would show that anyway); it never says which policy, nor its
definition. A policy that does not apply to you changes nothing you see.

- **Masked column.** If a column mask applies to you, the signal's name, state, time and snapshot
  id are shown, but not `observed`, `band` or `alert` (`values_hidden` is `true`). A mask covers
  every name the column has had, so a rename does not lift it, and a name the column once had
  stays hidden even after another column takes it. Other columns' values are shown. When any
  mask applies to you, values under a name the current schema no longer has are left out too,
  and a table whose metadata cannot be read hides all values from you.
- **Row filter.** If a row filter applies to you, every value-revealing number (bounds, null
  rates, bands, drift profiles and alert values) is left out for all columns. `volume`, `freshness` and `schema`
  stay: `last_write_at` shows when the table was last written anyway.
- **A masked column that was dropped, or renamed under a mask that is not bound to it** (`bound`
  is `no` in `lakana column-mask list`). All values are hidden, as the query path refuses such
  reads.
- **A kept table** (a failed check kept its data): the routes show aggregates and snapshot ids,
  never rows, current metadata or file locations.

### The history

`GET /api/v1/environments/{env}/namespaces/{path}/tables/{name}/health/signals` lists the
observations, newest first.

| Parameter | Meaning |
|---|---|
| `days` | How far back, from 1 to the kept period; 30 by default. A number outside the range is refused with `422` and the message names the range and `LAKANA_HEALTH__RETENTION_DAYS`. |
| `signal` | Only this signal. An unknown name is refused with `422`. |
| `column` | Only this column. |
| `limit` | Observations per page, 1 to 1,000 (100 by default). |
| `cursor` | The `next_cursor` of the previous page. |

The answer is `{"items": [...], "next_cursor": ...}`; `next_cursor` is `null` on the last page.
`LAKANA_HEALTH__RETENTION_DAYS` (90 by default, at least 7) is how far back `days` may reach. The
workers' hourly sweep (`LAKANA_RUN__SWEEP_INTERVAL`) deletes older observations, but keeps the
newest of each signal and column, so the current state never goes, and the first commit of
each of the table's last 31 writes that added data (see below for what one write is), so freshness keeps the history it is judged from however long ago they were. Each sweep handles at most
500 tables and the next sweep the next 500, so with more tables the deletion takes several hours
to come round. A message still waiting to be delivered when its signal is deleted is dropped with
it.

## Effects: warn, block, off

A fired signal warns by default: it is recorded, shown, and sent to the jobs that build the table
(see [Messages to the jobs that build the table](#notifications)). You
choose, per signal, between three effects:

| Effect | What it does |
|---|---|
| `warn` | The default. The signal is recorded, shown and sent to the building jobs' `notify:` when it fires. |
| `block` | A firing signal fails the run and sets the table back, as a blocking check does. |
| `off` | The signal is not evaluated for the table or column, and shows as `off`. |

**When a signal blocks.** Each `block` entry of a table adds one check to the table's task, named
`health_<signal>` (`health_range__price` for one column), marked generated like the checks of the
asset's header; a deploy refuses a hand-written check of the table with that name
([Names](checks.md#generated-checks)). It reads no rows: after the write, it looks at whether the
signal fired at any snapshot the run wrote (a Python asset that commits several times has every
commit judged, not only the last). When a failed attempt is tried again, every commit of the run
is judged for an `append`, `merge` or `history` write, since an earlier attempt's commits stay in
the table; for a write that replaces the table only the commits of the attempt that wrote last
are, since it replaced what the failed one had committed. `null_rate: block` or `range: block`
fails when any column whose effect is `block`
fired. When the signal fired, the check fails, the table is set back, and nothing downstream is
built, as for any failed blocking check. The run's failure message, the check's line in
`lakana runs show` and the task's log (`lakana runs logs`) give the check's text, which names no
value, because everyone who may read the run reads it:

> Check `gold.orders/health_volume` failed: health signal volume fired at snapshot 4711; `lakana table health gold.orders --env prod --signals` shows its usual band and new value to readers who may see them; fix the data the asset reads, or let such data through with health: {volume: warn} in the asset header (assets/gold/orders.sql).

The history shows the band and the value to those a mask or filter does not hide them from (see
[Who sees what](#who-sees-what)). `lakana check rows` of such a check says that it reads no rows and
names the same command. A first build that is set back is not published and keeps no signals, so
its text says so instead of naming the history:
`… fired at snapshot 4711; this first build is not published, so its health signals are not kept;
fix the data the asset reads, or let such data through with health: {volume: warn} in the asset
header`. A signal that fired without `block` never stops a run, and a signal without enough history
yet (`no_history`) never blocks. A view or an artifact never gets such a check.

**When a signal could not be judged.** A `block` signal that a commit of the run could not judge
does not pass in silence: the check is recorded as `warned` (and with `on_failure` `warn`), the run
goes on and the table is not set back. That is the case when the commit's files could not be read
within the health limits (more than 2,000 added files, or longer than 5 s), when computing the
signals failed, when nothing was recorded for the signal or the check's column, or when its own
observation is `no_metrics` for another reason than `no_rows`: the files carry no counts or bounds
for the column (`not_recorded`), the value is not a finite number (`not_finite`), or it did not
fit what is stored. A column without values (`no_rows`) had nothing to judge, and a signal without
enough history yet (`no_history`) is not due: both pass. The check's text says why and what to do,
and names no value:

> 1 check warned: `health_volume` (health signal volume could not be judged: computing it failed (snapshot 4711); the run went on: the server's log names the error, and the next commit is judged again).

It is in the run's message, `lakana runs show` and the task's log, and the notify targets of the
jobs that build the table get a `health` message with the same text whenever a row says why (a
`no_metrics` row, of the commit or of the check's own signal or column), once until the signal is
judged again; a signal with nothing recorded is told only by the run. It is one message per signal,
which names up to 10 of its columns that could not be judged and how many more. A delete-only commit
(one that adds no data file: a delete of whole files, or a merge-on-read commit that adds only
delete files) is not judged by volume and does not move its band: `volume` records it as `ok` with
`observed` `{"added": 0, "loaded": false}`, it never fires, and its columns, which it did not write,
are not counted as unjudged. It still counts as a write for freshness. Lakana takes a commit for
delete-only when it read the commit's added files and none was a data file, or when the snapshot
says `added-data-files` is 0, whatever `added-records` says (a writer that records explicit zeros
is treated the same); a summary without any counts is `not_recorded`. The band is learnt from the
loads among the table's last 60 commits (the newest 30 of them, or those of the commit's weekday
in the last 8 weeks, see "The `volume` band follows the day of the week"): a delete-only commit
counts toward those 60 but does not teach the band, so a table whose recent commits are mostly deletes can stay `no_history` (fewer than 8
loads in the window) until more loads arrive. A column
that never records a value can never be judged: `range` of a column without a range (text,
boolean, a nested type) and any column past the 200th. A deploy that knows the columns refuses
`block` on a column past the 200th (counted as the refusal table below says); for the rest, `lakana table show` marks the entry, as in
`range of note block (never judged: a string column has no range)`. Use `null_rate` for such a
column, or set it to `warn` or `off`. Which
signals block comes from the deployment the run started with; for `null_rate: block` and
`range: block`, which columns block comes from the effects of the current deployment, so a deploy
that lands while the run is going decides those. Such a deploy that sets a blocking signal `off`
also lifts its block for the commits after it: they record the signal as `off`, which never fires.

Write `health:` in the asset's `/* lakana … */` block, or as `health=` in `@asset(...)`: `off` for
every signal, or a mapping of signals to an effect. `null_rate` and `range` may instead name single
columns.

The header, with an example, is in [Asset front-matter](asset-front-matter.md#health-what-the-tables-signals-do);
[Notice a broken pipeline](../how-to/notice-a-broken-pipeline.md) walks through a blocked run.

A project default goes in [`lakana.yaml`](lakana-yaml.md#health) under `health:`; the asset's own
entries win over it. `freshness` cannot `block`: it fires between runs, when there is no write to
stop. A view, an external table and an artifact have no snapshots, so they take no `health:`.
Write `off` unquoted or quoted; `on`, `yes` and `true` are not effects. A deploy refuses a bad
`health:` with the file, the cause and the next step:

| Text | Cause |
|---|---|
| ``health: rows is not a health signal; use freshness, volume, null_rate, range or schema`` | A signal that does not exist. |
| ``health: volume must be warn, block or off, not loud`` | Any other effect. |
| ``health: freshness cannot block: it fires between runs, when there is no write to stop; use warn or off`` | `block` on `freshness`. |
| ``health: volume is about the whole table; give it warn, block or off, not columns`` | Columns under a signal that is not per column. |
| ``health: null_rate takes warn, block or off in lakana.yaml; name single columns in an asset's header`` | Columns in `lakana.yaml`. |
| ``health: range names column price, which gold.orders does not have (columns: order_id); fix the name or remove it`` | A column the table's `SELECT` does not return. |
| ``health: does not apply to a view, which has no snapshots to watch; remove it, or materialize the asset as a table`` | `health:` on a view. |
| ``health: range of c200 can never block: only the first 200 columns of a table are judged, and c200 is column 201; move it among the first 200, or set it to warn or off`` | `block` on a column past the 200th of the table: in the `SELECT`'s order, or, for an `append`, `merge` or `history` write to a table that exists, in the table's own order (its columns first, then those the `SELECT` adds), which is the order its commits judge. If that table's metadata cannot be read, the `SELECT`'s order counts. |

The deploy checks a column only when it knows the asset's columns: from a SQL asset's column
list. For a `SELECT *` and for a Python asset it cannot; an entry for a column the table does not
have then has no effect, and `lakana table show` marks it, as in
`range of pricee off (no such column)`.

The effects apply to a managed table from the next deploy on, or from its creation when a run
creates it after the deploy. A table that no asset builds, whose asset a deploy removed, or whose
repository was undeployed uses the defaults: every signal warns. `lakana table show NAME` lists
every effect that is not the default `warn`, in the order of its keys, as in
`Health (not the default warn): range of price off, volume block`.

A project in which a table declares `health:` (in the asset or as a default in `lakana.yaml`)
deploys manifest version 14. Upgrade the workers before you deploy it: a worker of an earlier
release refuses that manifest. A project without `health:` keeps its version.

## A compaction by another engine

Another engine, such as Spark, can write a table's rows into fewer files. It commits that as a snapshot
with the operation `replace`, and Lakana records only the `schema` signal for it: the rows are the
same, so there is nothing to compare.

Lakana does not take the operation's word for it. It compares what the new files state with what the
files they replace state: the number of rows, and for each column that is not nested the number of
nulls, the number of NaN values and, except for text and binary columns, the lowest and highest value.
The snapshot counts as a normal write, with all signals, if

- one of these differs, or the two snapshots state different numbers of rows for the whole table;
- a replaced file states one of these and another replaced file or a new file does not, or it cannot be
  read in the column's type (NaN values follow the next rule instead);
- any file counts the NaN values of a column, and a new file in which the column has a value does not, or
  the new files' total is not the total that the replaced files state. A replaced file that does not count them is taken as 0: files that
  Lakana writes never count them;
- a snapshot lists a file twice, or its files cannot be read;
- comparing takes longer than 5 seconds, for all snapshots of one commit together.

Apart from NaN values, what no replaced file states is not compared. These are statements in the files' metadata, not the rows
themselves, so equal ones do not prove equal rows.

`last_write_at` moves with such a snapshot, because the comparison is not made when a table is shown.

## Freshness

Freshness is judged between writes, so there is no commit to do it at: the workers check it hourly, with the other sweeps (`LAKANA_RUN__SWEEP_INTERVAL`),
and record a new observation only when its state or the last snapshot changes. It counts only
snapshots that added data: a compaction does not make a stale table fresh
([what counts as one](#a-compaction-by-another-engine)). A table built by a
scheduled job is late after twice the interval of that schedule, and never before the second run
after its last snapshot has passed, so a weekday job is not late over the weekend. With several
such jobs, the shortest limit counts. A table without one is late after 3 times the median gap
between its writes, and at least 1 hour; a schedule that cannot be read counts as none. For that
median, the snapshots within 10 minutes of a write's first snapshot count as one write: a run that
commits three times is one, so a table written in bursts is not late an hour after each run, and a
table written every 5 minutes has a write every 10, so it is late after an hour's stall. It reads the last 31 writes,
from at most the last 1,000 snapshots that added data, and with fewer than 8 writes the table
shows `no_history`. A table whose
building jobs are all scheduled and paused shows `off` with `observed.reason` `paused`: it is not
expected to change, and nothing is sent. When a job without a schedule builds it too (one that CI
or another tool starts), that job can write at any time, so the table is judged by its history.

The sweep handles at most 500 tables per run and the next run the next 500, so with more
tables a table's freshness is judged every few hours. A table that has not been written since the
upgrade to the release that introduced signals has no freshness until its next write. `freshness: off`
switches it off, and it cannot `block`: it fires between runs, when there is no write to stop.

## Notifications

A fired signal whose effect is `warn` is sent to the jobs that build the table: every job of the
environment's current deployments whose selection holds it and that declares `notify:` (see
[Get told when a job fails](../how-to/get-told-when-a-job-fails.md)). Each job gets one message
with the event `health`, through its own webhook and format. A table that no job with `notify:`
builds is only shown.

- **Once per firing.** A signal that keeps firing commit after commit sends one message, not one
  per run; it sends again only after an observation of the same signal and column that did not
  fire. A firing whose snapshot a check set back does not count. A firing that no job is told of,
  because no job with `notify:` builds the table at that moment, still counts as the last one: a job
  that gets `notify:` later hears of the signal only after it has been `ok` once.
- **`block`.** A firing that a run's own `health_<signal>` check judges fails the run, and the
  run's `failed` message names the check, so no `health` message is sent for it. A `block` signal
  that fires without such a check, in a write outside a run or in a run that started before the
  deploy that set `block`, is sent like a `warn` one.
- **What it says.** The title reads ``Lakana: table `gold.orders` needs a look in `prod` ``, then
  the signal's alert, the job and repository, the command `lakana table health TABLE --env ENV`
  and the delivery id. In `json` the event is `health`, `run_id`, `status`, `commit` and `trigger`
  are empty, and two keys are added: `table` and `alert`.
- **Values.** Whoever reads the channel is outside Lakana: nobody can ask whether a policy applies
  to them. For a table with any row filter, and for a `null_rate` or `range` signal of a table
  with any column mask, the alert names only the table, the signal, the column, the snapshot, the
  time and the next step, never the usual band or the new value. The message does not say why.
  Without a policy it is the signal's `alert` (see [Fields of a signal](#fields-of-a-signal)),
  with the band and the value.
- **Set back later.** A message already queued is still sent when a later check sets the
  firing's snapshot back: it tells of a firing that happened.

The alert of a `null_rate` signal of a table with a column mask reads:

> gold.orders: health signal null_rate of email fired at snapshot 4711 (03 Nov 06:00 UTC); `lakana table health gold.orders --env prod --signals` shows its usual band and new value to readers who may see them; check what fills email upstream, or set health: {null_rate: {email: off}} if this is expected

## Drift

A table can ask Lakana to watch what its columns hold, not only how many nulls and which range:
whether the amounts are suddenly a hundred times larger, or a country that was rare is now most
of the load. Drift is off until an asset opts in with a key of its own, `drift:`, in its
[header](asset-front-matter.md#drift-what-a-tables-columns-hold) or as `drift=` in
[`@asset(...)`](python-assets.md):

```yaml
drift: {columns: [amount, country], reference: previous, threshold: 0.2, every: 1h}
```

| Key | Default | Meaning |
|---|---|---|
| `columns` | required | The columns to watch, or `all` for the first 200 columns in the table's order. At most 200, each named once, each a column the `SELECT` returns. |
| `reference` | `previous` | What a new profile is compared with: `previous`, the table's previous profile, or a UTC date or time such as `2026-11-01T00:00:00Z`, the data the table loaded up to then. |
| `threshold` | `0.2` | The PSI from which a column fires, from 0.05 to 2.0. |
| `every` | `1h` | The least time between two profiles of the table, from `1h` to `30d`: `30m` is refused, `6h` and `1d` are fine. |

`drift: off` (or `false`, or no key) means no profiling; `on` and `true` are refused, because drift
needs its columns. Drift never blocks: the profile comes after the write. It is not a signal of
`health:`, and `health: off` does not switch it off. Once a deploy removes `drift:`, the table's
current signals leave its earlier `drift` rows out, and so does its word from the table's next
write; its history keeps them. When a deploy adds `drift:` back, the table's last drift result
counts again until its first new profile.

**What a profile holds.** After a write that added data, the worker profiles the rows that the
write added: the files of the new snapshot, not the whole table (a replace adds the whole table).
For every watched column it counts the rows and the nulls. A number, date or timestamp column also
gets its 101 percentiles and its mean; a text or boolean column its 20 most common values with
their counts and an approximate number of distinct values; any other type only its counts. The
counts come from every row, the rest from a sample of at most 1,000,000 rows, the same sample for
the same data. A profile reads the table as Lakana does, with no reader's policies; what you see of
it depends on yours (see [Who sees what](#who-sees-what)).

**When.** The worker that ran the write profiles it right after the task. The run may end
first: its `drift_due` counts the profiles still being judged, and `lakana run` and
`client.runs.wait` wait until it is 0, so a `table health` after them sees the result. A write
outside a run, and a profile that failed or whose worker stopped, is taken by the workers' sweep
(`LAKANA_RUN__SWEEP_INTERVAL`), at most 50 profiles and 5 minutes per sweep. A table that already
has a profile newer than `every` gets none, so a table written every 5 minutes is profiled once an
hour by default. A [compaction](#a-compaction-by-another-engine) and a write that adds no data (a
delete) are never profiled. A
profile never fails the write or the run: it is tried 3 times, and then recorded as `no_metrics`
for the whole table.

**The measure.** Each watched column is compared with the same column of the reference with the
population stability index (PSI): over the reference's deciles for a number, date or timestamp,
and over the reference's 20 most common values and the rest for text. The column fires when the
PSI is at least `threshold`, or when its share of nulls moved by 10 percentage points or more. The
PSI needs 100 non-null values on each side and the null rate 100 rows; with enough rows but too
few values, only the null rate is judged.

**The reference.** With `previous`, each profile is compared with the profile of the table's
snapshot before it. A reference time compares every profile with the snapshot that was current at
that time (the last one before it that added data); a deploy refuses a time that has not
happened yet. That snapshot is profiled once, the first time it is needed, and its profile is
kept as long as `reference:` names that time. If the table no longer has that snapshot
(maintenance expired it), the state is `no_metrics` with reason `reference_gone`. Moving the
reference is how you accept a change: the next load is then compared with the new one.

**States.** One `drift` row per watched column and profile, with the profiled snapshot:

| State | When | `observed.reason` |
|---|---|---|
| `ok` | The column is within `threshold`, and its null rate moved less than 10 points. | |
| `fired` | It is not; `alert` says how. | |
| `no_history` | There is nothing to compare with yet: the table's first profile, or a column the reference does not have. | |
| `no_metrics` | Nothing can be said. | `too_few_rows` (fewer than 100 rows on a side), `retyped` (the column's kind changed), `not_finite` (its values are NaN or infinite), `reference_gone`; for the whole table, `error` (the profile failed 3 times) or `unreadable` (it ran out of its 2 minutes) |

A `drift` row's `observed` holds `measure` (`psi` or `null_rate`), `psi`, `null_rate`, `rows`,
`nulls`, `not_finite`, `kind`, and, where the values were compared, `median`, `low` and `high` (the
10th and 90th percentile) of a number, or `top` and its `share` for text, plus `profile_id`. Its
`band` holds the same of the reference, `threshold`, `null_rate_shift` (0.1), `reference` and
`reference_snapshot_id`. The alert reads:

> gold.orders: drift of amount: median 42.1, usually 18.5; middle 80 % 30–80, usually 12–40 (PSI 4.02, alerts from 0.20; snapshot 4711 against snapshot 4690, 03 Nov 06:00 UTC); check the source for changed units, meaning or mix of amount; if the change is expected, the next load is compared with this one

A fired `drift` is sent once, as any other signal (see [Notifications](#notifications)): a column
that keeps drifting sends one message until a profile in which it did not. The message of a table
with any column mask or row filter names no value:

> gold.orders: drift of amount fired at snapshot 4711 (03 Nov 06:00 UTC); `lakana table health gold.orders --env prod --signals --signal drift` shows the usual and new values to readers who may see them; check the source for changed units, meaning or mix of amount

A deploy refuses a bad `drift:` with the file and the next step:

| Text | Cause |
|---|---|
| ``drift: names column amout, which gold.orders does not have; columns: lists columns of the table, or all`` | A column the `SELECT` does not return. |
| ``drift: columns: names 201 columns, and drift watches at most 200 per table; name the ones that matter most, or write all for the first 200`` | More than 200 columns. |
| ``drift: does not apply to a view, which has no snapshots to profile; remove it, or materialize the asset as a table`` | `drift:` on a view; an artifact and a model get the same text. |
| ``drift: reference: takes previous or a UTC date or time such as 2026-11-01T00:00:00Z, not yesterday`` | A reference that is not a time. |
| ``drift: reference: 2027-01-01T00:00:00Z has not happened yet; name a time that has passed, or previous`` | A reference time after the deploy. |
| ``drift: threshold: must be a number from 0.05 to 2.0 (the PSI from which a column alerts), not 5`` | A threshold outside the range. |
| ``drift: every: must be from 1h to 30d, such as 1h, 6h or 1d, not 5m`` | `every` outside the range. |
| ``drift: colums is not a key of drift:; use columns, reference, threshold, every or by`` | A key that does not exist. |
| ``health: drift is set with its own drift: key, not health:`` | `drift` under `health:`. |

A project in which an asset declares `drift:` deploys manifest version 17. Upgrade the workers
before you deploy it: a worker of an earlier release refuses that manifest.

### Read a table's profiles

Each profile is kept as data, and the reader of the table can see it:
`GET …/tables/{name}/profiles` lists them newest snapshot first, by the snapshots' sequence (a
reference profile of an old snapshot is listed under that snapshot, not first) (`{items, next_cursor}`, `limit` 1 to
1,000, 100 by default), and `GET …/tables/{name}/profiles/{snapshot_id}` shows one with its
columns. Both need `READ_TABLE`. A profile holds `snapshot_id`, `profiled_at`, `rows`, `sampled`
(the rows the values come from, `null` when every row was read), `reference` (whether
`reference:` names it) and, when shown alone, `columns`:

| Field of a column | Meaning |
|---|---|
| `name`, `kind` | The column, and `number`, `date`, `timestamp`, `category` or `other` (an [open list](stability.md#open-lists)). |
| `rows`, `nulls` | Every row the profile read, and the null ones. |
| `quantiles`, `mean` | The 101 percentiles (dates as days since 1970-01-01, timestamps as microseconds UTC) and their mean, of a number, date or timestamp. |
| `top`, `other`, `distinct` | The 20 most common values (`value`, `count`) of a text or boolean, the sampled rows outside them, and the approximate number of distinct values. |
| `counts_only` | A policy restricted the column when it was profiled, so no values were kept. |
| `values_hidden` | A column mask on the column, or any row filter, applies to you: `nulls` and every value are `null`. A policy that cannot be read hides every column's values. |

A snapshot without a profile answers 404 with code `table_profile_not_found`:

> gold.orders has no profile of snapshot 4711 in prod; `lakana table profile list gold.orders --env prod` lists the profiled snapshots.

`TableOut.drift` (`lakana table show`, `Table.drift`) gives the deployed `drift:`: `columns` (a
list, or `all`), `reference`, `threshold` and `every` in seconds; `null` for a table that does not
opt in. The Health tab of the web interface shows each `drift` row with its PSI and median (or most
common value), against the threshold and the usual value.

### In the web interface

Each `drift` row of a table's Health tab has **Show profile**. It opens the column's full profile in
a dialog, with its own address (`…/health?profile=amount`), so a link to it opens it too:

- the profile of the snapshot the signal judged, and under it the profile it was judged against
  (**Reference: snapshot 4820**), each with when it was profiled;
- for each profile, the column's kind, rows and empty rows (with their share), and the approximate
  number of distinct values; a number, date or timestamp adds its mean and its deciles (p0, p10 …
  p100 of the 101 percentiles), and a category its most common values with their rows and shares,
  and the rest as **Other**. Dates and timestamps are written as dates, a timestamp in your own time
  zone. The line "Values from a sample of 1,000,000 rows" says when the values come from a sample;
- **Profiled snapshots**: every profiled snapshot, newest first, 50 at a time with **Show more**,
  with when it was profiled and its rows. The one shown is marked **Shown**, and the reference
  **Reference** (the profile the signal was judged against, or the one `reference:` names).
  Pick a snapshot to see its own profile; the reference stands beside the judged snapshot only.

The dialog shows what the two routes above answer and nothing more. A column a policy restricted
when it was profiled shows its counts and "A policy restricted this column when it was profiled". A
column a mask or a row filter hides from you shows its rows and "Hidden by a column mask or row
filter", and no other value. A kind the interface does not know shows its counts and the kind as
sent. A profile the retention removed says so ("This profile is gone: the retention removed it"),
and the list offers the others. The figures are numbers in tables; there are no charts.

## How long signals are kept

| Setting | Default | Meaning |
|---|---|---|
| `LAKANA_HEALTH__RETENTION_DAYS` | `90` | How many days of observations are kept (7 or more); `days` of the history may reach this far. |

The workers' hourly sweep (`LAKANA_RUN__SWEEP_INTERVAL`) deletes older observations, but keeps the
newest of each signal and column, so the current state never goes. How the sweep treats freshness
history and what happens to a message still waiting is in [The history](#the-history). It deletes
older [drift](#drift) profiles too, but keeps each table's newest one, which the next profile is
compared with, and the profile a `reference:` time names for as long as it names it.

## Commands

| Command | What it does |
|---|---|
| `lakana table health NAME` | Shows the last maintenance, the last compaction if there is one, the newest result of each check, the readers of the default window and the current state of each health signal, with the alerts that fired. A table without signals says why: a managed table gets them with its next write, a view, an external table or an artifact has none, and a server older than health signals does not report them (upgrade it). |
| `lakana table health NAME --days N` | The same with the readers of the last N days. |
| `lakana table health NAME --signals` | Lists the history of the health signals, newest first; a signal whose snapshot a failed check set back has `(set back)` after its state. Narrow it with `--signal S`, `--column C` and `--days N`; page with `--limit N` and `--cursor X`. |
| `lakana table health NAME --output json` | Every field of the answer as JSON. |
| `lakana table show NAME` | Lists the effects of `health:` that are not the default `warn`, and marks one that names a column the table does not have. A table that opts into drift gets a `Drift:` line: its columns, its reference, its threshold and `every`. |
| `lakana table profile list NAME` | Lists the table's [drift profiles](#read-a-tables-profiles), newest snapshot first: the snapshot, when, the rows and the sampled rows, and whether `reference:` names it. Page with `--limit N` (1 to 1,000) and `--cursor X`; `--output json` prints the page. |
| `lakana table profile show NAME [SNAPSHOT]` | Shows one profile, the newest snapshot's without `SNAPSHOT`: per column its kind, rows, share of nulls, and the median with the 10th to 90th percentile or the three most common values; `values hidden` where a policy hides them. `--output json` prints the whole profile. |
| `lakana table show NAME --output json` | Includes `last_write_at`, `row_count`, `size_bytes`, `file_count`, `health` (the effects that are not `warn`, by `signal` or `signal.column`), `health_missing` (the keys of `health` that name a column the table does not have) and `health_never_judged` (the `block` column entries no commit can judge, with the reason), `owner` (`name` and `kind`, or `null`), `created_at`, `last_read_at`, `readers_7d` and `health_summary` (the [one word](#the-health-in-one-word)). |

Without a right to see the grants the command says that the readers are not shown, and why.

## SDK

`client.tables.health(environment, "namespace.table", days=None, readers=True)` returns a
`TableHealth` with `days`, `last_maintenance` (a `LastMaintenance` or `None`), `last_compaction` (a `LastCompaction` or `None`), `checks` (a list of
`CheckHealth`) and `readers` (a list of `Reader`, or `None`; `readers=False` asks the server to
leave them out, and nothing is audited). `Table.last_write_at`, `Table.row_count`,
`Table.size_bytes` and `Table.file_count` hold the numbers of the snapshot; they are `None` for a
server that is older than table health. `Table.health` holds the effects that are not `warn` (empty when
every signal warns, and from an older server), `Table.health_missing` the keys of it that name a
column the table does not have, and `Table.health_never_judged` the `block` column entries that no
commit can judge, with the reason (empty from an older server).
`Table.owner` (a `TableOwner` or `None`), `Table.created_at`, `Table.last_read_at`, `Table.readers_7d` and `Table.health_summary` (a `HealthSummary`, or `None` from an older server) hold the owner, the creation time, the last read, the readers of the last 7 days and the one word. [Table list](table-list.md) lists them for every table.

`client.tables.health(...).signals` is a list of `HealthSignal`, or `None` from a server older
than signals. `client.tables.health_signals(environment, "namespace.table", *, days=None, signal=None,
column=None, limit=None, cursor=None)` returns one `Page` (`items`, `next_cursor`), and
`client.tables.iter_health_signals(...)` yields every observation across the pages.

`client.tables.profiles.list(environment, "namespace.table", *, limit=None, cursor=None)` returns one
`Page` of `TableProfile` (without `columns`), `client.tables.profiles.iter(...)` yields
every profile across the pages, and `client.tables.profiles.get(environment, "namespace.table",
snapshot_id)` returns one `TableProfile` whose `columns` are `ColumnProfile`s, with `top` as
`TopValue`s. `Table.drift` is a `TableDrift`, or `None`.

## Audit

Seeing the readers of a table records who looked: when `readers` names anyone other than you, the
audit log gets an `ACTIVITY_VIEWED` event with `view` `table_readers`, the table, the `days` asked for
and how many readers were shown, never their names. It is written once per person, token and table per hour
(`LAKANA_AUDIT__VIEW_WINDOW_MINUTES`), so asking again or with other `days` adds nothing. Readers that
are only you, an empty list and `readers: null` record nothing. If the event cannot be written, the
request is refused with `503` and the message says so; try again in a moment, and if it keeps failing
ask the operator to check the server's database. The event and its fields:
[Runs, queries and deploys lists](lists.md#audit).

The rest of the health is not audited; a refusal is recorded as `AUTHORIZATION_DENIED`, as for any
table route.
