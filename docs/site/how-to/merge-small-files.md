# A table with many small files

After this guide the rows of a table that is loaded often are in a few larger files again. You need a table that Lakana
manages, and the rights `MAINTAIN_TABLE` on it and `SUBMIT_QUERY` on its environment. The `ADMIN` role gives both; to others an administrator can
grant the action `MAINTAIN_TABLE` beside a role such as `DATA_ENGINEER`.

Every load writes at least one new file. A table that gets a few rows every minute has thousands of small files after some
days, and each query has to open all of them. On an object store such as S3 that makes queries slow, because each file
costs several requests, and merging makes them faster. On a local disk opening a file costs almost nothing, so do not
expect faster queries there.

A **compaction** writes the rows of the small files into fewer, larger files. No row changes, and queries and loads go
on meanwhile.

## See what it would do

<!-- source: docs/examples/merge-small-files/run.sh#plan -->
```bash
lakana table compact silver.readings --dry-run
```

<!-- output: merge-small-files#plan -->
```text
Dry run for dev/silver.readings: 8 small files would become about 1 (8 rows)
```

`lakana table show NAME` shows how many files a table has now.

## Compact the table

<!-- source: docs/examples/merge-small-files/run.sh#compact -->
```bash
lakana table compact silver.readings
```

<!-- output: merge-small-files#compact -->
```text
Compacted dev/silver.readings: 8 small files became 1 (8 rows, 0 s)
```

In the web interface, open the table and choose **Actions**, then **Compact…**. The **Health** tab shows the last compaction,
as `lakana table health NAME` does.

Compacting again does nothing when there is nothing to merge:

<!-- output: merge-small-files#again -->
```text
dev/silver.readings has no small files to merge.
```

## What it does with your data

- **It takes only small files**: those whose rows need less than about 32 MB of memory. New files hold up to 128 MB in
  memory, or less if the table sets a smaller `write.target-file-size-bytes` (at least 4 MB). On disk they are smaller.
- **It proves that nothing changed.** Every value of the new files is compared with the old ones before anything is committed.
  If something differs, or if Lakana cannot compare it, nothing is committed and the table stays as it was.
- **Storage grows at first.** The old files stay as long as a snapshot names them, so that you can still read the table as
  it was. [`lakana table maintain`](../reference/cli/lakana-table.md#lakana-table-maintain) removes them once it expires those
  snapshots, by default after seven days.
- **A load comes first.** A compaction does not commit while a load or maintenance of the table waits or runs. If it could
  not merge anything for that reason, the command ends with exit code 7: run it again later. Of two compactions of a
  table the one asked for first goes on.
- **A large table takes several steps**, each a commit of its own. If the compaction stops or fails, the steps before it stay.
  It stops after `LAKANA_RUN__MAINTENANCE_TIMEOUT` (30 minutes by default); run it again to go on.

Lakana does not compact tables by itself: run the command when a table has become slow, or on a schedule of your own.

## When it does not merge

The command and the finished query say why. The **Health** tab says why as well, but for a failed compaction only that it failed.

| What it says | What to do |
|---|---|
| A load, maintenance or another compaction is queued or running. | Run it again when that has ended. |
| The table's checks failed or have not passed yet. | Repair the data and let the checks pass. |
| The table has row-level delete files. | Another Iceberg program wrote them. Write all rows again, for example with `lakana table replace`. |
| Some files take more memory than a whole new file may. | Nothing: they are not small once they are read. |
| The pages of some files do not tell how much memory they take. | Another program wrote them in an unusual way, or they have very many pages. Write all rows again, for example with `lakana table replace`. |
| A table property that Lakana's writes follow is not a whole number. | Correct or remove it ([Table properties](../reference/rest-api.md#table-properties-that-lakanas-writes-follow)). |
| A worker still runs an older release. | Upgrade every worker. |

Programs that follow a table's snapshots see a snapshot that changes no rows:
[Stored names](../reference/stored-names.md) says how to tell. Every step is in the audit log as `TABLE_COMPACTED`.
