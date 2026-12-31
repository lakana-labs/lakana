# See what your instance uses

Find out which environments, repositories, assets and tables take the workers' time and the storage, over a day, a month
or a year. This page is for an administrator of the instance: nobody else may read these records.

You need the `lakana` command line, signed in with a personal token of an administrator. The records begin when
the instance runs a release that has them; nothing is known about the days before.

## Look at the last 30 days

<!-- source: docs/examples/getting-started/run.sh#usage-list -->
```bash
lakana usage list
```

There is one row per environment and kind of use: `task` is the work of your projects, `interactive` the queries that
people and programs sent, `idle` the time in which workers waited. Each figure is explained in
[Usage records](../reference/usage.md#the-figures).

On a new instance the first rows appear after about a minute, and storage after the first day has ended (UTC).

## Find what costs the most

`--by` makes the list finer:

<!-- source: docs/examples/getting-started/run.sh#usage-by -->
```bash
lakana usage list --by asset --env dev
lakana usage list --by table --env dev
```

- **An asset with much `worker_seconds`** keeps a worker busy. Look at `failed_worker_seconds` first: that time was
  spent on attempts that failed or were cancelled.
- **An asset with much `memory_gib_seconds`** needs a large worker for a long time. The figure is an upper bound, so
  use it to compare assets, not to size a machine.
- **A table with much `history_bytes`** stores old versions. [`lakana table
  maintain`](../reference/cli/lakana-table.md) removes those you no longer need.
- **A table with much `bytes_written` and little `live_bytes`** is written again and again. Load only what is new, or
  run its job less often.
- **Much `idle`** means that you have more workers than work. Compare it with [how long work
  waits](why-is-it-waiting.md) before you stop one.

## Compare months

Give the first and the last day; both are included, and days are in UTC:

<!-- source: docs/examples/getting-started/run.sh#usage-month -->
```bash
lakana usage list --by repository --since 2026-11-01 --until 2026-11-30
```

The command says so when the period is not complete: its last day is not over, or it has no storage record. The
figures of a day grow until it is over. Workers store
their totals once a minute, and storage is recorded once a day for the day before. So compare finished months. A month
can be compared with the same month of the year before: 13 whole months are kept.

The storage figures are means over the days of the period, not the size at its end. What an environment stores now is
in `lakana env usage`.

## Read them in a program

`--output json` prints the period, `complete` and the entries. In Python:

<!-- source: docs/examples/getting-started/usage.py#usage -->
```python
import lakana

client = lakana.Client()
page = client.usage.list(by="repository")
print(page.since, page.until, "complete" if page.complete else "not complete")
for item in client.usage.iter(by="repository"):
    print(item.environment, item.repository, item.kind, item.worker_seconds)
```

A figure that does not apply or is not known is `None`. Interactive queries have only a worker time: [why](../reference/usage.md#interactive-queries-have-a-worker-time-only).

## See also

- [Usage records](../reference/usage.md): what each figure counts and leaves out, how long the records are kept and
  what they say about people.
- [Is my instance healthy?](instance-health.md): how much room the disks have now.
- [Watch Lakana with a monitoring system](watch-with-a-monitoring-system.md): waiting work and failures of the last
  minutes.
