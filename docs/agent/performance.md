# Performance: counted operations and timed benchmarks

Referenced from `CLAUDE.md` when you change what an operation asks of the database or the storage,
or want to make something faster. This page is for contributors. Its seconds describe one machine on
one day and promise nothing to users.

Two tools answer two questions:

| Question | Tool | Runs |
|---|---|---|
| Does this change make an operation ask for more? | the counted operations | in every pull request |
| How long does it take, and where does the time go? | the timed benchmarks | by hand, on a quiet machine |

Only counts fail a build. They are the same on every machine and in every run, so they need no
threshold and no second try. Seconds are not, so no test and no CI job looks at them.

## The counted operations

`packages/lakana-server/tests/test_counted_operations.py` runs fifteen operations (submit a query,
run one, read a page of its result, append, replace, merge, list tables, open a table's page, start a run and
others; `OPERATIONS` in `counted_world.py`) through the real server and the real query process and
compares what each needed with `scripts/counted-operations-baseline.json`. It runs in the 3.14
`unit` shards, on SQLite and local files, and takes about 3 s.
`test_counted_operations_integration.py` runs the same operations in `integration (services)`, on
Postgres and SeaweedFS, through a proxy that counts every HTTP request to the store, those of the
query process and all retries included. It takes about 25 s, containers included.

The baseline has three sections:

| Section | Holds | Checked |
|---|---|---|
| `everywhere` | database statements by verb and tables, commits, storage operations by verb and kind of object, query processes started and data files handed to them | in both |
| `local files` | bytes of data files written, bytes the query process read and sent, bytes of the result stored and read back | on SQLite |
| `object store` | requests by method, kind of object and sender, bytes of data files and results | in the integration tests |

A rise fails the test:

```text
'read the first page of a result' needs 1 more database statement (10, baseline 9).
  +1 SELECT environments (3 -> 4)
      1 from lakana_core/catalog/identity.py:51 in resolve_environment_id
      1 from lakana_core/catalog/query_service.py:625 in get_query_run
      1 from lakana_core/storage/resolver.py:910 in for_environment
      1 from lakana_server/api/platform/queries.py:1195 in get_query_result
```

For statements, commits, storage operations and requests the **total** decides, so one statement in
place of another passes. Each kind of bytes decides alone.

- **It rose and need not.** Reuse what the operation has already read, or read several rows or files
  with one request.
- **It rose and is worth it** (a new check of access, for example). Edit the numbers in the baseline
  by hand and give the reason in the pull request. The object store's numbers may rise too: add the
  label `ci:integration`, or run the integration module, and edit those as well.
- **It fell.** The test passes with a warning. Lower the baseline in the same pull request, or the
  next change spends the room:

  ```bash
  uv run python -m scripts.counted_operations --lower
  uv run python -m scripts.counted_operations --lower --object-store   # needs Docker
  ```

  The command never records a rise, and changes nothing when an operation's test failed or an
  operation was not counted.
- **Only bytes moved, and the change updates pyarrow, DuckDB or pyiceberg.** The new version writes
  or reads its files differently. Set the new numbers by hand (or lower them) and name the update in
  the pull request.
- **A new operation** is a new entry of `OPERATIONS`; the same command records it. It must check
  that it did its work, change nothing the other operations read, and give the same counts alone and
  in any order.

Not counted, because the number would change between two runs or two machines: the bytes of Iceberg
metadata and of JSON answers (ids, times and durations have varying lengths), how often the worker
looks for a cancel while a query runs (twice a second), the seconds. On local files nothing counts
which files the query process opens, and the bytes it read are DuckDB's own figure for the last
statement. So the SQLite tests do not see a query process that runs its query twice or reads files
once more. The integration tests do: the proxy counts each of its requests. Signing a URL sends no
request and is not counted.

## The timed benchmarks

```bash
uv run python -m scripts.benchmarks --directory ~/.cache/lakana-benchmarks
```

starts a real server and worker on SQLite and local files, makes small tables, and takes about a
minute. `--object-store` uses Postgres and SeaweedFS in containers instead. The result is
`result.json` in that directory; everything else is removed at the end. `--only` chooses scenarios:

| Scenario | Measures | Large sizes |
|---|---|---|
| `tiny` | a query of ten rows, from its submission to its first row, by phase | `--runs 30` |
| `extension` | a query process on local files, made to load httpfs and made not to, wall and processor time | `--runs 30` |
| `large` | a scan, two selective filters, an aggregation, a join, one and all columns, a largest value | `--rows 85000000` (10 GB) |
| `snapshots` | commit and query while a table of one file is replaced again and again | `--snapshots 1 100 1000` |
| `merges` | the same while every row of a small table is merged again and again | `--snapshots 1 100 1000` |
| `files` | commit and query while a table gathers small files, ten in each commit | `--files 10 1000 10000` |
| `users` | queries a second and waiting time with several people | `--users 1 8 32 --workers 4` |

`--setting NAME=VALUE` gives the query processes an environment variable, to see what a change would
bring before writing it. The rows come from a seed (`--seed`), so two runs read the same data.

Every query is checked once against DuckDB alone on the same files with the same limits. Other rows
end the run; its seconds stand beside Lakana's. Rules for a number that goes into this page:

- Nothing else runs on the machine. The large table is refused, before it is begun and between its
  parts, when less than 6 GB of disk would stay free (`--keep-free`).
- Compare two versions on one machine, one after the other, and look at the spread before the
  median.
- A number that measures the set-up is thrown away. So the worker's pause between two looks for work
  counts only in `tiny` and `users`; everywhere else the worker looks again every 5 ms, which on
  Postgres is itself some load. One person
  alone in `users` starts each query at a random moment, and has no queries a second (see hot path
  4).
- The extension's signature check stays on, also in a comparison.
- An optimisation is worth merging from 10 % on, and never at the price of a safety check.

## First results (28 December 2026)

This is where the work started. What pull request 2 changed since is under
[From a request to its first row](#from-a-request-to-its-first-row-28-december-2026).

Measured on an Intel i7-12700KF (20 threads), 30 GB of memory and a SATA disk on which a small write
takes 4 ms to be safe, with Python 3.14.4, DuckDB 2.0.1 and pyiceberg 0.12.0, on the product code of
commit `ef9e70ddc`. Lakana's version was 0.26.2.dev4, the development version between 0.26.1 and
0.27.0. The programs could use 10 GB of memory. The numbers, with their spread, are in
`scripts/benchmarks/results/2026-12-28.json`; the trials under hot paths 1 and 6 and the count of
manifests under 1 were made once, by hand, with throwaway changes, and are not in it. "Local" is
SQLite and local files, "store" is Postgres and SeaweedFS on the same machine. Times are medians.

**A tiny query, from its submission to the first row** (30 runs):

| Phase | Local | Store |
|---|---|---|
| accepted by the server | 27 ms | 49 ms |
| waiting for a worker's next look | 514 ms | 532 ms |
| tables resolved and access checked | 28 ms | 93 ms |
| query process: Python started, modules imported | 99 ms | 111 ms |
| query process: database opened | 26 ms | 26 ms |
| query process: httpfs loaded | 30 ms | 28 ms |
| query process: configured, planned, run | 13 ms | 15 ms |
| result stored, outcome committed | 18 ms | 16 ms |
| first row fetched | 29 ms | 55 ms |
| **whole** (the median of the sums) | **794 ms** | **975 ms** |
| whole, with the SDK's default `wait` | 867 ms | 1,977 ms |
| DuckDB alone | 12 ms | 40 ms |

**Tables**: queries without the wait for a worker's next look, against DuckDB alone (5 runs).

| Query | Local, 85 million rows, 9.8 GB, 136 files | Store, 8.5 million rows, 13 files |
|---|---|---|
| scan of 9 columns | 11.5 s (DuckDB 9.6 s) | 1.01 s (0.73 s) |
| 100 rows by the sorted column | 0.30 s (0.04 s) | 0.41 s (0.07 s) |
| the rows of one of 2 million customers, scattered | 2.30 s (1.92 s) | 0.44 s (0.14 s) |
| aggregation into 500 groups | 0.65 s (0.37 s) | 0.45 s (0.10 s) |
| join with 500 rows | 0.65 s (0.35 s) | 0.65 s (0.10 s) |
| one column of 16 | 0.34 s (0.05 s) | 0.51 s (0.05 s) |
| all 16 columns | 10.3 s (9.8 s) | 1.22 s (0.91 s) |

On local files Lakana adds 0.26 to 0.38 s to six of the eight queries, 0.5 s to the one that reads
all 16 columns and 1.9 s to the scan. The scan's first runs came right after the table was written
and one of them took 31 s, so read that number with care.

**Snapshots and files**: the median of the last ten commits before each size, and a query that reads
the whole table. The first commit of a table is a single sample ("one commit"), and the first
replacement finds an empty table and deletes nothing: these two rows show where a table starts, not
a median.

| Table | Commit, local | Finding the files, local | Commit, store | Finding the files, store |
|---|---|---|---|---|
| 1 file, replaced once (one commit) | 47 ms | 35 ms | 180 ms | 99 ms |
| 1 file, replaced 100 times | 387 ms | 67 ms | 1.2 s | 0.56 s |
| 1 file, replaced 300 times | not measured | not measured | 3.2 s | 2.0 s |
| 1 file, replaced 1,000 times | 4.7 s | 0.51 s | not measured | not measured |
| 10 files, 1 append (one commit) | 110 ms | 33 ms | 168 ms | 73 ms |
| 1,000 files, 100 appends | 114 ms | 87 ms | 0.56 s | 0.63 s |
| 3,000 files, 300 appends | not measured | not measured | 1.3 s | 2.3 s |
| 10,000 files, 1,000 appends | 844 ms | 0.67 s | not measured | not measured |

Short tests ran on the machine during part of the local run of this table, so its smaller
differences mean little; its growth does.

**Several people**, each running the tiny query again and again for 30 s, locally:

| Workers | People | Queries a second | Median | Slowest 5 % from |
|---|---|---|---|---|
| 1 | 8 | 4.2 | 1.8 s | 2.0 s |
| 1 | 32 | 4.0 | 7.7 s | 8.0 s |
| 4 | 8 | 12.2 | 0.6 s | 0.8 s |
| 4 | 32 | 11.4 | 2.7 s | 3.0 s |

On the store, one worker reached 3.3 queries a second with 8 and with 32 people. One person alone is
left out: hot path 4 says why.

## From a request to its first row (28 December 2026)

Four changes on the way of a query, on the same machine: one OpenBLAS thread in the query process, an
idle worker that looks for a query every tenth of a second, manifests fetched side by side and kept
by the worker, and httpfs only for remote files. "Before" is commit `0d07122b3`, "after" is
`1edb6ea00`. The two builds ran in turn; each number is the median of the runs' medians. All runs
are in `scripts/benchmarks/results/2026-12-28-to-the-first-row.json`.

**A tiny query** (3 runs of 30 locally, 4 of 30 on the store):

| Phase | Local, before | after | Store, before | after |
|---|---|---|---|---|
| accepted by the server | 27 ms | 27 ms | 48 ms | 49 ms |
| waiting for a worker's next look | 536 ms | 50 ms | 592 ms | 59 ms |
| tables resolved and access checked | 29 ms | 24 ms | 82 ms | 78 ms |
| query process: Python started, modules imported | 98 ms | 94 ms | 113 ms | 105 ms |
| query process: database opened | 24 ms | 14 ms | 26 ms | 14 ms |
| query process: httpfs loaded | 32 ms | 3 ms | 28 ms | 22 ms |
| query process: configured, planned, run | 13 ms | 13 ms | 15 ms | 15 ms |
| result stored, outcome committed | 19 ms | 20 ms | 16 ms | 18 ms |
| first row fetched | 24 ms | 27 ms | 40 ms | 44 ms |
| **whole** (the median of the sums) | **798 ms** | **283 ms** | **951 ms** | **424 ms** |
| whole, with the SDK's default `wait` | 869 ms | 340 ms | 1,001 ms | 595 ms |
| whole, without the wait for a worker | 273 ms | 238 ms | 376 ms | 394 ms |

The last line shows no gain on the store: the query process is 25 ms shorter there too (188 to 163
ms), but the runs differ by more than that. With the default `wait`, a run on the store took 1.0 or
1.5 s before, and 2.0 s in an earlier series, depending on which of its looks came just too early.

**Several people**, each running the tiny query again and again, locally (2 runs of 20 s):

| Workers | People | Queries a second, before | after | Median, before | after |
|---|---|---|---|---|---|
| 1 | 1 | | | 0.91 s | 0.32 s |
| 1 | 8 | 4.1 | 5.5 | 1.8 s | 1.4 s |
| 1 | 32 | 4.0 | 5.2 | 7.7 s | 6.1 s |
| 4 | 1 | | | 0.70 s | 0.26 s |
| 4 | 8 | 11.9 | 19.5 | 0.64 s | 0.40 s |
| 4 | 32 | 10.6 | 13.8 | 2.9 s | 2.2 s |

**Finding the files** of a query on a table of many appends of ten files. The worker knows the table
from the second query on:

| Table | Before | First query after | Later queries after |
|---|---|---|---|
| 1,000 files, local | 88 ms | 90 ms | 16 ms |
| 10,000 files, local | 682 ms | 623 ms | 53 ms |
| 1,000 files, store | 443 ms | 330 ms | 245 ms |

Measured again at commit `d457992f7`, which checks the length of every manifest: once locally, in
three runs in turn on the store. The store's numbers move a lot between runs (before: 437 to 667 ms
here, 621 to 879 ms in an earlier series; later queries after: 214 to 433 ms here, 223 to 273 ms in
the earlier series), so the slowest later query is about as slow as the fastest before. On the
store, 144 ms of what is left sign the 1,000 URLs.

**Large scans** are as fast as before (1 GB on the store, 4 runs in turn; seven of eight queries
within the spread, the join 10 % faster, the query process 3 to 15 % shorter). A first single run said 77 % slower; it did not
repeat.

### What the looks cost an idle system

An idle worker sends one indexed statement every tenth of a second, and its whole poll once a second
as before. Measured for 30 s with Postgres, in percent of one processor:

| Workers | All workers, before | after | Postgres, before | after | Statements a second, before | after |
|---|---|---|---|---|---|---|
| 1 | 6.0 % | 8.1 % | 2.7 % | 3.7 % | 30 | 42 |
| 8 | 31.9 % | 52.8 % | 11.1 % | 20.9 % | 159 | 246 |

So a look a tenth of a second apart costs about 1 % of a processor per worker in the database and 2
to 3 % in the worker. That is little enough to do without `LISTEN`/`NOTIFY`, which would need a
connection of its own per worker and a second way for SQLite. Only a query ends the pause early; a
deploy or a task still waits up to a second.

### Threads fetch, they do not parse

Reading 100 manifests from the store took 273 ms one after the other and 71 ms with eight threads
that only fetch the bytes, while one thread parses. Threads that also parse took 358 to 413 ms: the
parser is Python code that gives up the interpreter lock at every small read, and the threads wait
for each other. Local files gain nothing from threads (114 against 123 ms for 200), so they are read
in turn. The further away the store, the more it brings: with a delay added to each request, 100
manifests took 1.35 s against 0.11 s at 2 ms, and 7.2 s against 0.91 s at 30 ms.

### What httpfs costs (#294)

Every query process loaded the extension, also one that read only local files. Measured again with
one OpenBLAS thread (2 runs of 30), on local files:

| | Wall | Processor time |
|---|---|---|
| query process with httpfs | 147 ms | 0.193 s |
| query process without | 125 ms | 0.127 s |

That is 15 % of the query process and 34 % of its processor time, and about 9 % of a tiny query
without the wait. So a query process now loads it only when it reads remote files
(`reads_remote_files` in `query_child.py`). On the object store it still takes 22 ms, and there a
query cannot read without it. The check of the extension's signature was on in every run and stays
on.

## Catalog and commits (28 December 2026)

Writes, the metadata database and the artifact sweep, on the same machine. "Before" is commit
`56ca458d2`, "after" is `1303acecd`. The two builds ran in turn, twice each; each number is the mean
of the two runs' medians. All runs, and the numbers taken by hand, are in
`scripts/benchmarks/results/2026-12-28-catalog-and-commits.json`. Short tests ran on the machine
during the first local runs.

**A commit** to a table of one small file (median of the last ten before each size), and to one of
many appends:

| Table | Local, before | after | Store, before | after |
|---|---|---|---|---|
| replaced once (one commit) | 36 ms | 40 ms | 211 ms | 266 ms |
| replaced 100 times | 325 ms | 63 ms | 1.35 s | 0.30 s |
| replaced 200 times | not measured | not measured | 2.44 s | 0.32 s |
| replaced 300 times | 1.10 s | 0.11 s | not measured | not measured |
| merged once (one commit) | 47 ms | 28 ms | 246 ms | 230 ms |
| merged 100 times | 1.05 s | 0.13 s | 3.94 s | 0.57 s |
| merged 200 times | not measured | not measured | 7.28 s | 0.60 s |
| merged 300 times | 4.54 s | 0.31 s | not measured | not measured |
| 1,000 files, 100 appends | 122 ms | 48 ms | 0.55 s | 0.23 s |

The rows "one commit" are single samples and mean nothing alone. **The first query** of a worker that
does not know the table yet finds its files sooner as well: after 300 replacements in 23 ms in place
of 125 ms locally, after 200 on the store in 127 ms in place of 193 ms. Later queries are as fast as
before, since the worker remembers the manifests.

A table that already carries such manifests loses them with its next replacement or merge. Its older
snapshots keep theirs until they expire.

**By hand:**

| What | Before | After |
|---|---|---|
| the sweep of an artifact with 200,000 files in 20 versions | 63.6 s | 3.8 s |
| memory of a commit that prunes, 10 versions of 10,000 files each | 70 MB | 36 MB |
| maintenance of a table of 150 appends, 30 snapshots kept, local files | 1.95 s | 0.14 s |
| memory of its reading, 400,000 files in 200 manifests that 30 snapshots list | 70 MB | 96 MB |
| list of 1,000 tables on the store | 2.9 s | 0.46 s |
| list of 1,000 tables on local files | 0.25 s | 0.26 s |

The sweep read all live manifests once for every 500 rows and now does so for every 10,000. A run
that is stopped continues elsewhere in the artifact the next time, so its size no longer decides
whether it is ever finished.

Maintenance (its "after" is `5a9e168cd`) opened a manifest again for every snapshot that lists it and now
reads each once. It keeps the paths for the length of the run, in case somebody commits meanwhile.

## Queries larger than their memory (28 December 2026)

A table of 20 million rows as Parquet behind a local web server, one query at a time, 4 threads,
the files of the table already in memory. The same query once with DuckDB's limit at 1 GB (it needs
the disk) and once at 7 GB (it fits); medians of three runs. All runs are in
`scripts/benchmarks/results/2026-12-28-larger-than-memory.json`.

| Query | 1 GB, before | 1 GB, with a scratch directory | Fits in 7 GB | Most disk used |
|---|---|---|---|---|
| aggregate into 20 million groups | fails | 1.74 s | 1.01 s | 1.5 GB |
| join of 20 million rows | fails | 1.63 s | 1.12 s | 0.6 GB |
| sort of 20 million rows | fails | 2.88 s | 1.51 s | 1.2 GB |

So needing the disk costs 1.5 to 1.9 times the time here, on a fast local disk with encrypted files.
**Queries that fit are as fast as before** (mean of three medians, builds in turn): ten rows 142 ms
before and 143 ms after, no table 140 and 142 ms, an aggregate of 20 million rows 178 and 175 ms.
The differences lie within the spread of the runs. Not measured: a slow or network disk, several
large queries at once, and data many times larger than the memory.

## What a monitoring system costs (29 December 2026)

One read for `/metrics` (`lakana_core.runs.metrics.read_facts`) with 25 queries in the last 10 minutes and a growing
history: as many past queries, runs and tasks each, over 90 days in 5 environments. Every database was new. Median of 30
reads, on the same machine as the database:

| Past queries | SQLite, never analysed | Postgres 16, before `ANALYZE` | Postgres 16, after |
|---|---|---|---|
| 5,000 | 3.4 ms | 6.3 ms | 6.8 ms |
| 100,000 | 3.4 ms | 6.9 ms | 6.6 ms |
| 400,000 | 3.4 ms | 6.5 ms | 6.9 ms |

The history does not matter. What is counted does: with 6,000 queries in the last 10 minutes it is 32 ms on SQLite, and
21 and 20 ms on Postgres. A server reads at most once in 10 s.

**The first figures here were wrong.** They said 26 ms for SQLite with or without statistics, but came from a file that
an earlier run had analysed. Without statistics, which is how every SQLite instance runs, the first version read every
query a person ever sent: 3.7, 19.4 and 66.8 ms for the three sizes. Postgres before its first `ANALYZE` did the same and
also scanned `runs` (52 ms at 400,000). So measure a statement on a **new file that nothing has analysed**. The traps, each
with its way out in the code:

- `task_run_id IS NULL` is a search by index that finds nearly all rows. A `CASE` around it hides it from the planner.
- `GROUP BY status` makes SQLite walk the index on `status`. An expression around it prevents that.
- A range with one end is a third of the table to Postgres without statistics. A range with both ends is narrow.
- `IN (SELECT id FROM environments)` is a join whose size Postgres guesses too high. A list of ids is not.

`SEARCH` in a plan of SQLite does not mean few rows. `test_runs_metrics.py` therefore compares the index and the columns of
every read, and the test on Postgres counts the rows each scan touched, before and after `ANALYZE`.

## What the usage records cost (29 December 2026)

**Recording.** A query's end takes 4.9 µs more in the worker and a task's 6.9 µs (median of 20,000; 99 % below 9 µs), with no
statement; the counted operations have not changed. A commit adds up the sizes of the table's snapshots, 0.83 ms per
1,000 snapshots, and stores them in the `UPDATE` it sends anyway. Each worker writes its totals once a minute from a
thread of its own.

**Reading** 13 months (396 days) with 1,000 assets and 1,000 tables on each day, 396,000 rows in each of the two tables
(91 and 93 MB in Postgres, 365 MB together with a catalog of 100,000 tables in SQLite). New databases; first page of
100, median of 5 reads by `read_usage`:

| Period, by | SQLite, never analysed | SQLite, analysed | Postgres 16, never analysed | Postgres 16, analysed |
|---|---|---|---|---|
| 31 days, environment | 45 ms | 44 ms | 51 ms | 21 ms |
| 31 days, table | 71 ms | 70 ms | 110 ms | 27 ms |
| 13 months, environment | 609 ms | 605 ms | 636 ms | 128 ms |
| 13 months, repository | 909 ms | 887 ms | 1,182 ms | 166 ms |
| 13 months, asset | 953 ms | 952 ms | 274 ms | 193 ms |
| 13 months, table | 988 ms | 985 ms | 354 ms | 193 ms |

The time grows with the days asked for, by the index on `day`, and not with what is kept. Every page adds up the whole
period again, so a caller that wants all entries asks for pages of 1,000.

**How long a removal waits.** Whoever removes an environment or a repository waits for the transaction that writes usage
rows, never the other way round (`hold_parents`). The longest wait of a probe on Postgres: 0.6 s beside a worker with
10,000 things, 0.75 s beside the fold of 10 workers with 10,000 things each, 3.9 s beside the storage of 100,000 tables,
once a day. `insert_rows` sends the rows as JSON for this: one statement for each row took 16 s for those tables. In
SQLite no wait was over 0.05 s.

## Many people at once (29 December 2026)

One server on PostgreSQL and SeaweedFS with the default settings and two workers, all limited to
1,024 open files, everything on one machine of 20 threads with other work on it. Each simulated
person opens pages, reads tables and results, and now and then runs a query, appends or starts a
pipeline, with a mean pause of 10 s; every stage ran for 210 s.

| People | List of tables, median | Small query, median | Heavy query, median | Server's open files, most |
|---|---|---|---|---|
| 10 | 0.06 s | 0.4 s | 1.8 s | 31 |
| 25 | 0.05 s | 0.4 s | 1.8 s | 52 |
| 50 | 0.05 s | 0.5 s | 2.7 s | 65 |
| 100 | 0.11 s | 2.0 s | 4.3 s | 108 |
| 200 | 1.2 s | 20 s | 18 s | 212 |

No request failed in these stages. At 200 people the queries wait for the two workers. Ten people
who followed at once first met the rest of that queue; their medians over the next five minutes were
close to the first row's (0.08, 0.4 and 1.9 s). All processes together held at most 31 connections
to PostgreSQL.

Taking turns costs a single quick request about 0.1 ms: medians of 4.42 to 4.50 ms with it and 4.32
to 4.46 ms without, in four processes of 1,500 requests each. That is within the spread. Not
measured: several servers, PostgreSQL on another machine, and slow clients.

The load comes from `scripts/benchmarks/load.py`. Two long runs wait for a larger disk and have not
been made. One command starts each, after a look at the free space of the disks it writes to:

```bash
uv run python -m scripts.benchmarks.long day --directory /mnt/ssd/lakana-day      # 50 people, 24 hours, 110 GB free
uv run python -m scripts.benchmarks.long large --directory /mnt/ssd/lakana-large  # a table of 100 GB, 250 GB free
```

## A query process that waits (29 December 2026)

Each worker keeps one query process started, with its modules imported, for the next query
(`lakana_worker/ready_process.py`). Measured with one worker and the setting
`LAKANA_WORKER__READY_QUERY_PROCESS` off and on in turn, twice each; both runs are given. All
numbers are in `scripts/benchmarks/results/2026-12-29-ready-query-process.json`.

| | Local, off | on | Store, off | on |
|---|---|---|---|---|
| small query, median of 30 | 249, 264 ms | 162, 179 ms | 353, 365 ms | 292, 303 ms |
| 8 people, queries a second | 6.3, 6.6 | 11.4, 12.5 | 3.8, 4.0 | 8.5, 8.6 |
| 8 people, median | 1.19, 1.23 s | 0.62, 0.65 s | 2.03, 2.07 s | 0.91, 0.93 s |

It helps when queries queue as well, because the next process starts at the hand-over, on another
processor, while the query runs. On a machine whose processors are all busy it helps less; that was
not measured. The waiting process has 62 MB resident, of which 22 MB are its own.

## Joins on object storage (30 December 2026)

DuckDB cannot size files it reads by address with a field-id map: it planned every table as one row
and could hold the large side of a join in memory. A read now tells it the rows of the snapshot
(`explicit_cardinality`). A table of 80 million rows (679 MB), one of 20 million and one of 1,000,
on SeaweedFS on the same machine, 4 threads, 1.8 GB for a query; medians of 3 to 7 runs, both ways
in turn. All runs are in `scripts/benchmarks/results/2026-12-30-rows-for-the-planner.json`.

| Query | Before | After | Peak memory before | after |
|---|---|---|---|---|
| 80 million rows joined with 1,000 | 2.85 s | 0.57 s | 2.3 GB | 0.8 GB |
| the same with 600 MB for the query, 1 GB of temporary files | 2 of 3 runs fail | 0.62 s | | 0.7 GB |
| the same from local files (right before) | 0.43 s | 0.44 s | 0.2 GB | 0.2 GB |
| all three tables joined | 4.61 s | 1.56 s | 2.0 GB | 1.6 GB |
| 80 million joined with 20 million (right before) | 1.65 s | 1.70 s | 1.8 GB | 1.8 GB |
| aggregate into 1,000 groups | 0.53 s | 0.49 s | 0.8 GB | 0.8 GB |
| aggregate into 20 million groups | 2.43 s | 2.46 s | 2.0 GB | 2.0 GB |
| one column | 0.46 s | 0.39 s | 0.4 GB | 0.4 GB |

Queries without a join gain nothing; their differences lie within the spread. What DuckDB still does
not know is the values in a column: it takes a comparison in `WHERE` to keep a fifth of the rows,
however few they are, on local files too.

## Hot paths, ranked

By measured effect. "Tried" means that a throwaway change was measured, not that it is ready.

1. **A replaced table gets slower with every replacement: done.** Each replacement left a manifest
   that names only the file it deleted, and every later snapshot carried all of them. They are left
   out now, for merges too, see [Catalog and commits](#catalog-and-commits-28-december-2026). What
   still grows with the number of snapshots is the table's metadata file; expiry keeps it short.
2. **Finding the files of a query read every manifest: done, but for the filter.** What is left:
   Lakana hands over all files, also those the manifest's own bounds rule out for the query's
   filter. The counted filter over 12 files needs 45 requests on the store for one row when the
   worker knows the table (69 when it does not, as every time before); leaving the other 11 files
   out would bring it to 12, because each file costs the query process three. It would also save signing them,
   0.14 ms a file.
3. **The wait for a worker: done.** From half a second to a twentieth, see above. The SDK's `wait`
   now looks after 0.05 s first and lets the pause grow by half.
4. **Idle OpenBLAS threads: done** in the query process: 1.60 s of processor time became 0.19 s. The
   server, the worker and a Python task's process still start them when they import numpy. It costs
   them about 1.4 s of processor time once, no measurable wall time and nothing afterwards, so they
   were left alone.

   For one person alone the first run said the opposite, 1.59 queries a second as shipped and 0.96
   with one thread. That was the set-up: a loop without pauses falls into one of two rhythms with
   the workers' 1 s sleep, 0.95 or 1.7 queries a second, and both settings show both. So `users`
   starts one person's queries at random moments. The repeats are in the result file of the first
   measurement.
5. **Every query starts Python and imports its modules: done.** The worker starts the next process
   ahead, still for one query only; see "A query process that waits". Opening the database (14 ms)
   and httpfs (22 ms on the store) still come after the request.
6. **An append reads every manifest of the table: done.** It opens only those it wrote itself.
7. **The same rows of the metadata database are read again: done where it was cheap.** A query of
   one table sends 45 statements in place of 54, an append 31 in place of 45, a merge 43 in place of
   59, a table's page 58 in place of 66 (`_find_table_in`, `current_rows` and the row handed to
   `for_environment`). With the database on the same machine the time does not change by more than
   two runs differ. With 1 ms added to each statement an append takes 357 ms in place of 397 ms, a
   merge 187 ms in place of 211 ms and resolving a query's tables 87 ms in place of 101 ms; a
   table's page gains nothing measurable. What is left are mostly the reads of the authorization
   (groups, grants, the environment and the table for each decision). They stay as they are: each
   decision reads what it decides on.
8. **httpfs: done**, see above.
9. **Each page of a result reads the whole result again.** `_stored_file`
   (`lakana_server/api/platform/queries.py:726`) reads the file into the server's memory for a page
   of 100 rows. Timed by hand, wherever the page lies:

   | Result | Local | Store | Tried: only the end of the file and the page's batch |
   |---|---|---|---|
   | 90 MB | 31 ms | 180 ms | 2 ms local, 31 ms store |
   | 899 MB | 300 ms | 1.6 s | 2 ms local, 44 ms store |

   With the default limit of 256 MB for a result, a page costs up to about 0.1 s locally and 0.5 s
   on the store, and that much memory. A fix is not small, so it is not made: the storage interface
   can read an object's end but no range of it, and the file does not say which batch holds a row.
   The worker would have to record the rows of a batch, and older results need the old way.
10. **Listing tables reads one metadata file per table: done on an object store.** Up to eight are
    read side by side. The number of requests is the same, two for each table; on local files a list
    of 1,000 tables takes a quarter of a second, nearly all of it parsing.

### Not measured

- 100 GB, and tables or people beyond the sizes above; the 10 GB table on the object store (1 GB
  there); more than one worker on the object store.
- An object store or a database on another machine, so network delay is missing from every number.
- Reading from a cold disk: the 9.8 GB table was partly in memory.
- Schema changes, runs of a pipeline and Python tasks, by time.