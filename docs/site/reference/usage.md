# Usage records

Lakana records how much each environment, repository, asset and table used per day: the time of the workers, the memory of
their processes, the bytes they read and wrote, and the storage. This page says what each figure counts and what it
leaves out. How to look at them: [See what your instance uses](../how-to/see-what-your-instance-uses.md).

An administrator reads the records with `lakana usage list`, `client.usage.list()` or
[`GET /api/v1/usage`](rest/usage.md). There are no prices in them, and the web interface does not show them.

## The kinds

An entry has a `kind`. A later release may add one, so do not rely on the list being complete.

| Kind | What it is | Its names |
|---|---|---|
| `task` | An attempt of a run's task, with the queries it asked for. | environment, repository, asset |
| `interactive` | The queries that people and programs asked for outside a task, table previews included, as one sum. | environment |
| `maintenance` | The maintenance of a table. | environment, table |
| `deploy` | A deploy, a rollback or an undeploy. | environment, repository |
| `idle` | Workers that waited for work or looked for it. | none |
| `table_storage` | The files of a managed table. | environment, repository, table |
| `dropped_table_storage` | The files of a dropped table that can still be restored. | environment, repository, table |
| `artifact_storage` | The files of an environment's artifacts. | environment |
| `code_storage` | The code archives of an environment's deployed project versions. | environment |

`by` says which names the answer lists: `environment` (the default), `repository`, `asset` (the assets of `task`) or
`table` (the tables of storage and maintenance). What has no such name is one entry per repository or environment.
The repository of a table is the one whose current deployment declares it.

## The figures

A figure that does not apply or is not known is `null`, never 0.

| Figure | What it counts |
|---|---|
| `worker_seconds` | The time in which a worker did this and nothing else. A worker does one thing at a time. While it waits for a Python task's process it also serves queries: such a query takes its own time, and the task gets the rest. |
| `failed_worker_seconds` | The part of `worker_seconds` that ended in a failure or a cancel, on the day it ended. |
| `cpu_seconds` | Processor time of the processes that did the work. |
| `memory_gib_seconds` | Memory over time, in GiB times seconds. **An upper bound:** the highest memory of each process times how long it ran its work. A process that needs 4 GiB for one second of a minute counts as 240. |
| `bytes_read` | Bytes that the queries read from storage. For a Python task also the bytes that its readers downloaded, so the rows of a query's result count a second time there. |
| `bytes_written` | Bytes of data files added to a table, whoever wrote them, the files that maintenance writes again included. |
| `live_bytes` | The files of a table's current version, or the files of the artifacts or the code. The mean over the days whose storage is recorded. |
| `history_bytes` | The files that only a table's older versions still need. The same mean. |

**For a query, the time of its process begins when the process gets the query.** A worker starts one process ahead of
the next query ([`LAKANA_WORKER__READY_QUERY_PROCESS`](settings.md)). The memory it holds while it starts and waits
belongs to no query and is in no figure. Its processor time, start included, counts for the query it then runs.

A query that is [tried twice](../how-to/stop-a-query.md#a-query-that-runs-out-of-memory-is-tried-twice) counts with both
tries: their worker time, processor time, memory and bytes read add up.

Lakana takes `cpu_seconds`, `memory_gib_seconds` and `bytes_read` as each process reports them, but never more than a
machine could do in the time the process ran. Take them as a guide, not as a proof.

### Interactive queries have a worker time only

`cpu_seconds`, `memory_gib_seconds` and `bytes_read` of `interactive` are always `null`. Lakana does not store them in
these records. In an environment where one person works, a day's sum would be that person's queries, and the
processor time, memory and bytes of a query are shown to whoever sent it and to nobody else.

### Adding up

The `worker_seconds` of all kinds add up to `measured_worker_seconds`, the whole time of the workers, which each worker
measures on its own. The two agree to about 1 %. With an environment chosen, `measured_worker_seconds` is `null`,
because idle time belongs to no environment.

These are **not counted**:

- the scheduler, the hourly sweep, notifications and connection tests, which run beside a worker's other work;
- the processes of the server, the catalog database and the object storage;
- up to a minute of a worker that was killed or lost its power;
- external tables, whose files are not Lakana's;
- a table whose size is not known yet: its figures are `null`.

## How new the figures are

- **Work:** each worker stores its totals once a minute and when it stops. While the catalog database is away a worker
  keeps them in memory and stores them later, on the day they belong to; an outage of more than two days loses the
  days before that.
- **Storage:** once a day, by the first hourly sweep after midnight UTC, for the day that ended. A day on which no
  sweep ran has no storage figures, and `storage_days` says how many days the means are taken over.
- **`complete`** in the answer is `true` once the period is over and the storage of its last day is recorded. A
  period that includes today is never complete: its figures still grow. A period whose last day has no storage record,
  such as one before the records began, is not complete either, and stays so.

A day is a day in UTC. With [`LAKANA_RUN__SWEEP_INTERVAL`](settings.md) at `0` nothing records the storage and nothing
removes old records, so `complete` stays `false`.

## How long they are kept

The running month and the 13 whole months before it, so that a month can be compared with the same month a year ago.
The hourly sweep removes older days. There is no setting for it.

- **Renamed:** a record keeps the name of its day, so a renamed table or asset shows as two entries.
- **A dropped table** keeps its name in the records of the days it existed until they are removed, up to 13 months
  after its files are gone.
- **An environment that was removed for good:** its worker time stays without the names of environment, repository and
  asset, so that old months still add up. Its storage records are removed.
- **A deleted repository:** its name and those of its assets are removed from the records in the same way. The
  environment stays. A repository or an environment that you make again under the same name starts with no records:
  the old time belongs to no name any more.

## Who may read them

Only an administrator of the instance (the `ADMIN` role on the instance), with a personal token or a browser session.
Anyone else gets a `403`, whichever environment they name. The right to manage an environment is not enough; whoever
has it sees what the environment stores now with `lakana env usage`.

**No record names a person.** There is no user, service account, token, e-mail address or query in them. On an
instance with few people the sums can still point at one of them: the worker time of the interactive queries of a day
tells how long that day's queries ran. The list of queries already shows that to an administrator, query by query.

## The answer

| Field | What it says |
|---|---|
| `items` | The entries of this page, by environment, kind, repository and name. |
| `next_cursor` | Where the next page starts; `null` on the last. |
| `since`, `until` | The first and the last UTC day, both included. Without them, the last 30 days with today. All pages have the period of the first, also after midnight. |
| `complete` | Whether the period is over and its last day's storage is recorded. |
| `storage_days` | How many days of the period have recorded storage. |
| `measured_worker_seconds` | The whole time of the workers. |

What may change in a release: [the stability promise](stability.md#usage-records).
