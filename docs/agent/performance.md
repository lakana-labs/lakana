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

`packages/lakana-server/tests/test_counted_operations.py` runs fourteen operations (submit a query,
run one, read a page of its result, append, merge, list tables, open a table's page, start a run and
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

### Hot paths, ranked

By measured effect. "Tried" means that a throwaway change was measured, not that it is ready.

1. **A replaced table gets slower with every replacement (PR 3).** 1,000 replacements of one small
   file: the commit went from 47 ms (one commit) to 4.7 s and a query's search for files from 35 ms
   to 0.51 s; on the store, 300 replacements were enough for 3.2 s and 2.0 s. Each replacement
   leaves a manifest that names only the file it deleted, and pyiceberg's overwrite carries all of
   them into the next snapshot (476 replacements: 476 manifests, 475 without a live file). A
   pipeline that replaces a table every hour is there in six weeks. Cause: `stage_snapshot`
   (`lakana_core/catalog/writes.py:593`) with pyiceberg's `_OverwriteFiles._existing_manifests`.
   Tried: leaving out manifests without a live file, together with number 6, made replacements 191
   to 200 take 103 ms in place of 766 ms (medians). A merge uses the same producer
   (`catalog/merge.py:707`); it was not measured.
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
5. **Every query starts Python and imports its modules.** 94 ms, and 14 ms more to open the
   database, of the 126 ms a query process lives (`lakana_worker/query_child.py`: duckdb, pyarrow,
   numpy). A process started ahead of the next query, still used for one query only, could hide up
   to about 108 ms of 283 ms locally, and 119 ms (141 ms with httpfs) of 424 ms on the store: now
   the largest part of a tiny query. It brings nothing when queries queue, since then no worker has
   time to start one ahead. The isolation of the process must not change.
6. **An append reads every manifest of the table (PR 3).** `new_data_file_paths`
   (`lakana_core/catalog/append.py:292`) opens all of them to find the files of the new one: 114 ms
   per commit at 100 appends, 844 ms at 1,000. Tried: opening only those with the new snapshot's id
   made appends 291 to 300 take 101 ms in place of 225 ms (medians).
7. **The same rows of the metadata database are read again (PR 3).** 54 statements for a query of
   one table, 14 of them for the same environment (`catalog/identity.py:51`,
   `storage/resolver.py:910`, `catalog/service.py:2891`), 8 for grants and groups
   (`grants/authorization.py:451`); 45 for an append, 8 of them for health signals
   (`catalog/health_read.py:382`); 66 for a table's page. On one machine this is part of about 30 ms
   on SQLite and of 93 ms on Postgres. It weighs more when the database is further away.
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
10. **Listing tables reads one metadata file per table (PR 3).** 4 tables, 4 files, 8 requests on
    the store. Counted, not timed.

### Not measured

- 100 GB, and tables or people beyond the sizes above; the 10 GB table on the object store (1 GB
  there); more than one worker on the object store.
- An object store or a database on another machine, so network delay is missing from every number.
- Reading from a cold disk: the 9.8 GB table was partly in memory.
- Merges, schema changes, runs of a pipeline and Python tasks, by time.
- Whether compaction or the expiry of snapshots removes the manifests of hot path 1.