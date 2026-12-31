# Choose a machine

This page says which machine carries how many people, how many workers to start on it, and when to
set one worker aside for pipelines. Every number on it was measured. What was not measured is listed
[at the end](#what-was-not-measured).

## Three sizes

| | Small | Medium | Large |
|---|---|---|---|
| Processor threads | 4 | 8 | 16 |
| Memory | 8 GB; 12 GB with Python tasks | 16 GB; 24 GB with Python tasks | 32 GB |
| Workers | 1 | 2 | 4 |
| `LAKANA_WORKER_MEMORY` | `3g` | `4g` | `4g` |
| People it carries well | 20 | 50 | 100 |

"People" are colleagues who work with Lakana at the same time, not accounts. In the measurement each
of them did something every 10 seconds on average: half of it was opening pages, nearly half running
queries, mostly small ones, and the rest adding rows to a table. A pipeline of six SQL tasks started
every minute. Ten people who only run heavy queries need more than ten of these.

Set the two values in the bundle's `.env`, for Medium `LAKANA_WORKERS=2` and
`LAKANA_WORKER_MEMORY=4g`, and run `docker compose up -d`.

The processor threads matter most for the number of people, and the memory for the size of a query.
A query gets half of its worker's limit: about 1.4 GB with `3g` and 1.8 GB with `4g`. A larger sort or join
goes on on disk and takes longer ([Memory limits](deploy-with-compose.md#memory-limits)).

## What was measured

The server, the workers, PostgreSQL and SeaweedFS ran on one machine that was limited to the given
processor threads, with a table of 1 GB (8.5 million rows) and 1 GB of memory for a query. The times
are those of a small query from sending it to its rows, waiting included: the median, then the
time that 95 of 100 queries stayed under.

| Threads, workers | 40 to 50 people | 80 to 100 people | 200 people | 300 people |
|---|---|---|---|---|
| 4 threads, 1 worker | 0.5 s, 2.9 s | 8.1 s, 14 s | | |
| 8 threads, 1 worker | 0.5 s, 2.7 s | 10 s, 16 s | 40 s, 45 s | |
| 8 threads, 2 workers | 0.3 s, 0.8 s | 0.9 s, 3.4 s | 7.7 s, 11 s | |
| 16 threads, 4 workers | 0.4 s, 0.5 s | 0.4 s, 1.0 s | 1.8 s, 3.6 s | 9.4 s, 13 s |

An empty cell was not measured.

- **More workers help more than more threads.** With 8 threads, a second worker brought the median at
  80 to 100 people from 10 s to 0.9 s.
- **Beyond these numbers people wait.** No request was refused, and the times were normal again once
  the waiting queries were done.
- **From about 200 people on, one server is the limit**, not the workers. Pages then take 0.7 s with
  four workers, and 3 s at 300 people. Start a second one: [Run several servers](run-several-servers.md).
- **The largest tables measured** had 1 GB under this load and 10 GB with one person.

### Memory to plan for

| Part | Memory |
|---|---|
| Server | 2.5 GB |
| Each worker | its whole limit, `LAKANA_WORKER_MEMORY` |
| Object storage (SeaweedFS) | 1.6 GB |
| PostgreSQL | 0.2 GB |
| Each Python task | its container's limit, `LAKANA_RUN__TASK_MEMORY`, 2 GB by default. One runs in each worker at most. |

The sizes above are these figures added up, with some room for the system.

### Disk to plan for

Add this to the room your tables need:

| | Small | Medium | Large |
|---|---|---|---|
| Stored results of queries | 200 GB | 500 GB | 1 TB |
| Temporary files | 10 GB | 20 GB | 40 GB |

The first line is calculated from the measured load for eight hours on every working day, and for results
that are deleted after 30 days ([How long a result is kept](download-a-query-result.md#how-long-a-result-is-kept)).
People who work less, or a shorter period, need less in proportion. The figures for the temporary files are the most the
workers use with the default settings. Use an SSD: the tables, the database and the temporary files
share the disk in the bundle.

## Pipelines beside many people

Every worker takes both queries and pipelines, one piece of work at a time. **On a small, busy instance a
pipeline can therefore wait for minutes.** A pipeline that takes 7 seconds on its own took, with 80 to
100 people at work:

| Workers | Longest time of the pipeline |
|---|---|
| 1 | 445 s |
| 2 | 237 s |
| 4 | 9 s |

If that is too long and you have fewer than four workers, add a worker first, or run the pipelines at a time when few
people work. **From four workers on, set one aside for pipelines.** It takes no queries of people, so a
pipeline does not wait behind them: set `LAKANA_WORKERS=3` and `LAKANA_WORKERS_PIPELINE=1` in
`.env` and run `docker compose up -d`. The three others still take everything, pipelines too, so nothing
stops when the fourth is away, and all four together still need four times
`LAKANA_WORKER_MEMORY`. `lakana worker list` shows `pipeline` in the column `takes` for the new one.
With fewer than four workers do not do this: people would lose a third or half of the workers that
answer them. More about the kinds of workers:
[Separate workers](deploy-with-compose.md#separate-workers-for-ad-hoc-queries-and-pipelines).

## What was not measured

- Three workers for everything and one for pipelines, against four that share all work. The advice
  above follows from how the work is handed out, not from a comparison.
- The size **Small** with its `3g`: the measured worker had `4g`.
- A machine with this little memory. The measurements limited the processor threads only.
- The released version itself. The measured build handed out requests as this release does, but some
  heavy queries failed because the workers did not yet share the room for temporary files, and the
  load was not repeated since.
- Python tasks, merges and table maintenance beside many people.
- Several servers under this load, and a slow network between the parts.
- Tables of 100 GB, and a load that goes on for a whole day.

If your work differs much, start with the next larger size, and watch the instance for the first
weeks: [Is my instance healthy?](instance-health.md).
