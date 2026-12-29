# Loading a local file

`lakana load` writes a file from your machine into a table of the bronze layer, once. It is for
exploring, testing and teaching: a first look at a file, a table for a test, a lesson. A table
you clean up, and anything that should run again, belongs in an asset; a
[Python asset](python-assets.md) reads files with the [files helper](ingest.md#files).

The tutorial [Getting started](../tutorials/getting-started.md#load-a-file) shows a first load.

## Command

| Command | What it does |
|---|---|
| `lakana load FILE TABLE` | Reads `FILE`, shows its columns and row count, asks, and writes the rows into `TABLE`. A bare name means `bronze.<name>`. |

| Option | Meaning |
|---|---|
| `--env` | The environment (default: the profile's). |
| `--write` | `replace` (the default) swaps the table's rows; `append` adds to them. A first load creates the table either way. |
| `--format` | The file's format, when its extension does not say: `csv`, `parquet`, `arrow`, `json`, `ndjson`, `xlsx`, `xlsm`, `xlsb`, `xls` or `ods`. |
| `--sheet` | A spreadsheet's sheet (default: the first). Spreadsheets only. |
| `--header-row` | The row of the column names in a CSV file or a sheet, counted from 1 (the default); `0` for none, and the columns are named `column_1`, `column_2`, and so on. |
| `--yes` | Do not ask. Required without a terminal, and in a protected environment (with `--break-glass`). |
| `--break-glass`, `--reason` | Write to a protected environment outside a run, as `lakana table append` does: needs `MANAGE_ENVIRONMENT`, audited. |

What the command does, in order:

1. It refuses a protected environment without `--yes`, `--break-glass` and `--reason`, before it
   reads the file: recurring loads into production belong in an asset.
2. It asks the server how large one upload may be (`LAKANA_APPEND__MAX_BYTES`, 256 MiB by
   default) and refuses a larger file before it reads it. A small Parquet or Arrow file can
   hold far more rows than its size suggests, so the command reads it a piece at a time and stops,
   refused, as soon as the rows read pass the limit. A Parquet file is first measured from its
   metadata, and each piece holds about as many rows as fit in what is left of the limit. A
   column with a dictionary, or of text views, is measured before it is unpacked. A column that
   holds several values a row (a list, a struct, a tensor) is refused before any row is read,
   because a table stores none.

   A crafted file can understate its size in its metadata, so on Linux the command reads a
   Parquet or Arrow file in a separate process whose memory the operating system caps at twice
   the limit plus 256 MiB (768 MiB for the default limit), whatever the number of cores. A file that needs more is refused as
   larger than one upload, with the same next step, and the command itself is never short of
   memory. macOS and Windows do not enforce that cap: there the file is read in the command's
   own process, bounded by the metadata and the measurements above, and a crafted file can still
   take far more memory than the limit before it is refused. Load files you did not make on
   Linux, or with an asset.

   A CSV or JSON file is read whole, so each column's type is inferred from every row, and its
   rows are measured before they are sent.
3. It reads the file and checks with the server, without sending a row, that the load would
   succeed: the layer, your rights, the namespace, and the columns of a table that exists.
4. It shows the columns and the row count and asks.
5. It writes the rows, but only while the table is still as it was when it checked; if someone
   changed it in between, the load fails and nothing is written.

## Formats

| Format | Extensions | Read with |
|---|---|---|
| CSV | `.csv` | pyarrow, with each column's type inferred, as `lakana table append` reads it |
| Parquet | `.parquet`, `.pq` | pyarrow |
| Arrow | `.arrow`, `.ipc`, `.feather` (file or stream), uncompressed | pyarrow |
| Newline-delimited JSON | `.ndjson`, `.jsonl` | pyarrow; the text must be UTF-8, and each line one JSON object of at most 1,000,000 bytes, without `NaN`, `Infinity` or a whole number below -2^63 or of 2^64 or more |
| A JSON array | `.json` | the files helper's reader; needs the `assets` extra |
| Spreadsheets | `.xlsx`, `.xlsm`, `.xlsb`, `.xls`, `.ods` | the files helper's reader; needs the `assets` extra |

The `server` extra reads the first four. A JSON array or a spreadsheet needs the `assets` extra
of the `lakana` package as well; without it, the command says what to install.

A column that is empty in every row has no type to infer and is refused, naming the column:
fill it or drop it. A column name that appears twice is refused too. A dictionary-encoded column
(a category column from pandas, for example) is loaded as its values. A compressed Arrow file is
refused, as the server refuses compressed uploads: write it uncompressed, or as Parquet. Any
other column whose type a table cannot store is refused, naming the column.

## SDK

```python
import pyarrow as pa

import lakana

client = lakana.Client()
rows = pa.table({"id": [1, 2], "name": ["Ada", "Bea"]})
result = client.tables.load("dev", "bronze.customers", rows, expected_snapshot_id="none")
print(result.rows, result.created, result.snapshot_id)
```

`client.tables.load(environment, "bronze.table", data, *, write="replace",
expected_snapshot_id=None, break_glass_reason=None, dry_run=False)` returns a `LoadResult` with
`snapshot_id` (`None` for a dry run), `rows`, `created` and `dry_run`.

| Argument | Meaning |
|---|---|
| `data` | A `pyarrow.Table`, a `RecordBatch`, or anything `pyarrow.table()` accepts. For a dry run, an empty table of the columns to check. |
| `write` | `"replace"` or `"append"`. A first load (`expected_snapshot_id="none"`) creates the table whichever is given. |
| `expected_snapshot_id` | The table's current snapshot as you read it (`Table.snapshot_id`), or `"none"` for a table that does not exist yet, which the load then creates. The load commits only while that still holds, and raises `Conflict` otherwise; it is never sent again. Without it, a missing table raises `NotFound`, which says to pass `"none"`. |
| `break_glass_reason` | Write to a protected environment outside a run: 10 to 500 characters, needs `MANAGE_ENVIRONMENT`, audited. |
| `dry_run` | Run every check, the columns against an existing table included, and write nothing. |

`client.tables.upload_limit()` returns the server's `LAKANA_APPEND__MAX_BYTES`, or `None` for a
server that does not say.

## More rows than one request

A load, an append and a replace send their rows in one request, at most
`LAKANA_APPEND__MAX_BYTES` (256 MiB by default). To write more rows into any managed table, begin
an upload, send the rows in parts, and commit them as one snapshot:

```python
import pyarrow as pa

import lakana

client = lakana.Client()
with client.tables.begin_upload("dev", "gold.scores", write="replace") as upload:
    for start in range(0, 3_000_000, 1_000_000):
        upload.add(pa.table({"id": list(range(start, start + 1_000_000))}))
    result = upload.commit()
print(result.rows, result.snapshot_id)
```

`client.tables.begin_upload(environment, "namespace.table", *, write="replace",
evolve_schema=False, sources=None, source_versions=None, break_glass_reason=None,
expected_snapshot_id=None)` runs every check the write runs first (your rights, a protected
environment, the sources, `expected_snapshot_id`), so a write you may not make is refused before
any rows are sent. `upload.add(data)` sends the rows, split into as many parts as the server's
limit needs; every part must have the first part's columns, in the same order, with the same
types. `upload.commit()` writes every part as one snapshot, through the same checks, audit and
lineage as `replace`; nothing is visible in the table before it. `write` is `"replace"` or
`"append"`: a merge or a history write compares every row with the table at once and cannot be
sent in parts. `expected_snapshot_id="none"` creates a missing table at the commit.

Leaving the `with` block with an error withdraws the upload (`upload.abort()`), and nothing is
written. An upload that is neither committed nor withdrawn expires
`LAKANA_TABLES__UPLOAD_TTL_SECONDS` after its last part (one hour by default), and the worker's
sweep deletes its parts. One upload holds at most `LAKANA_QUERY_LIMITS__MAX_WRITE_ROWS` rows,
and you may hold 16 open uploads at once. A part or a commit whose answer is lost (a broken
connection, a 502, 503 or 504) is sent once more after a short wait; the server answers a repeat
with the first answer and writes nothing twice, and while the first commit is still writing the
SDK asks again every few seconds until it has finished. A commit that failed before it wrote (a
conflict, a refusal, a storage error) can be sent again. If the server could not learn whether a
commit landed, the upload stays marked: a repeated commit raises `Conflict` (code
`upload_outcome_unknown`) naming the table, and you look at its latest snapshot rather than send
the rows again. The same answer comes when the server was killed in the middle of a commit: a repeated
commit is first told that the first one has no result yet (code `upload_commit_running`), and
`upload_outcome_unknown` when it asks again two minutes later. A commit that still runs is not taken for a
dead one, however long it takes. Once the commit has begun, the upload takes no more parts.

## REST route

`POST /api/v1/environments/{env}/namespaces/{path}/tables/{name}/load`, with the rows as an
uncompressed Arrow IPC stream in the body (`Content-Type: application/vnd.apache.arrow.stream`).
The route refuses a table outside bronze before it reads the body, for every client alike.

| Query parameter | Meaning |
|---|---|
| `write` | `replace` (the default) or `append`. |
| `expected_snapshot_id` | As in the SDK. |
| `break_glass_reason` | As in the SDK. |
| `dry_run` | `true` to check only. |

The answer is `{"snapshot_id": ..., "rows": ..., "created": ..., "dry_run": ...}`. The body has
the limits of an append: `LAKANA_APPEND__MAX_BYTES`, `LAKANA_APPEND__MAX_ARRAYS`,
`LAKANA_APPEND__MAX_CONCURRENT` and `LAKANA_APPEND__READ_TIMEOUT_SECONDS`
([settings](settings.md)). `GET /api/v1/info` reports the first as `upload_max_bytes`.

## Who may load

`WRITE_TABLE` on the table; a load that creates the table needs `CREATE_TABLE` as well. The
command also needs `READ_TABLE`: it reads the table's current snapshot to pin the write to it.
In a protected environment, a load outside a run always needs break glass (`--break-glass
--reason`, `break_glass_reason` in the SDK and the route), which needs `MANAGE_ENVIRONMENT` and
is audited; the dry run checks this too, so nothing is uploaded before the refusal.

## Errors

| Status or exit | When | Message |
|---|---|---|
| `422`, exit 8 | a table outside bronze | `` `lakana load` loads into bronze only: load into `bronze.customers` and transform it into `silver.customers` with an asset. `` |
| `404`, exit 6 | the namespace does not exist | ``Namespace `bronze.raw` does not exist in 'dev': create it with `lakana ns create bronze.raw --env dev`, then load again.`` |
| `404` | the table does not exist and no `expected_snapshot_id` was sent (the SDK and the route; the command always sends one) | ``Table `bronze.customers` does not exist in 'dev': a first load passes expected_snapshot_id=none, which creates it.`` |
| `403`, exit 5 | no `WRITE_TABLE` (or `READ_TABLE` for the command), or no `CREATE_TABLE` for a first load | the permission |
| `403`, exit 5 | a protected environment without break glass | ``Environment 'prod' is protected: only runs of the deployed project version may write. See `lakana run`.`` |
| `403`, exit 5 | break glass without `MANAGE_ENVIRONMENT` | the permission |
| `409`, exit 7 | the table changed since the command looked at it | ``bronze.customers changed during the write; retry.`` |
| `409`, exit 7 | the command expects the table not to exist (`expected_snapshot_id` is `none`), but it has data; refused before any rows are read | ``bronze.customers already has data, so it cannot be created again. A run or load that creates a table: retry, it will update the table. A call that sets expected_snapshot_id: pass the table's current snapshot id or leave it out.`` |
| `422`, exit 8 | the file's columns do not fit the existing table | the column that differs, as for an append |
| exit 5 | a protected environment without `--yes`, `--break-glass` and `--reason` | `` `prod` is protected: a load there needs --yes --break-glass --reason REASON (MANAGE_ENVIRONMENT, audited); recurring loads belong in an asset `` |
| exit 10 | a file larger than one upload may be | `big.parquet (300000000 bytes) is larger than one upload may be (256 MiB); load it with a Python asset and a directory or object-store connection` |
| exit 10 | a Parquet or Arrow file that needs more memory to read than the cap allows (Linux) | `bomb.parquet is larger than one upload may be (256 MiB) once read; load it with a Python asset and a directory or object-store connection` |
| exit 3 | a JSON array or spreadsheet without the `assets` extra | `reading .xlsx needs the assets extra: pip install 'lakana[assets]'` |
| exit 2 | you answer no | `Aborted.` |
| exit 8 | a CSV or NDJSON file that is not UTF-8 | `data.csv is not UTF-8 (byte 0xfc at position 6); convert it to UTF-8 and run the command again` |
| exit 8 | a file without columns (such as a JSON file `[]`) | `empty.json has no columns; a load needs at least one column and one row: add them and load it again` |
| exit 8 | a CSV, JSON or spreadsheet without rows (only a header) | `hdr.csv has no rows, so there is nothing to load and no column types to infer; add rows and load it again` |
| exit 8 | a column that is empty in every row | ``nullcol.csv: column `b` has no values in any row, so its type cannot be inferred; fill it or drop it, then load it again`` |
| exit 8 | a column name twice | ``dup.csv has the column `a` more than once; rename one and load it again`` |
| exit 8 | a compressed Arrow file | `zeros.arrow is compressed, which Lakana does not read: write it uncompressed (or as Parquet) and load it again` |
| `422` | a column name twice in the rows of a load that would create the table (the SDK and the route) | ``Column 'a' appears more than once in the rows sent; rename one and load again.`` |
| exit 8 | the file is missing or cannot be opened | `Cannot read data.csv: No such file or directory.` |
| exit 8 | the file cannot be read in its format, nests deeper than the helpers read, or has a column a table cannot store | the file and the cause |

## Audit

A load writes through the same code as an append or a replace: a first load and a replace record
`TABLE_WRITE`, an append `TABLE_APPENDED`, with the principal, the rows and the snapshot.
