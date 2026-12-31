# Metrics

The address `/metrics` of the server answers a monitoring system in the
[OpenMetrics](https://prometheus.io/docs/specs/om/open_metrics_spec/) text format: how much work waits, whether the
workers are alive, and how the runs and queries of the last 10 minutes ended. How to switch it on, a Prometheus
configuration and alerts to start with: [Watch Lakana with a monitoring system](../how-to/watch-with-a-monitoring-system.md).

## The metrics

Every metric is a gauge: a value of this moment, or of the last 10 minutes. A label has only the values listed here.

| Metric | Label | What it says |
|---|---|---|
| `lakana_work_queued` | `kind`: `interactive`, `pipeline` | Work that waits for a worker. |
| `lakana_work_oldest_wait_seconds` | `kind`: `interactive`, `pipeline` | How long the longest-waiting of it has waited, in steps of 10 seconds; 0 when nothing waits, or for less than one step. |
| `lakana_work_running` | `kind`: `interactive`, `pipeline` | Work that runs now. |
| `lakana_worker_slots` | `kind`: `interactive`, `pipeline` | How much the alive workers can run at once. 0: no worker takes this kind. |
| `lakana_workers` | `state`: `alive`, `lost` | Workers that report in; workers that stopped within the last hour, unless a restart on the same host replaced them. |
| `lakana_worker_memory_highest_ratio` | | The largest share of its memory limit that an alive worker uses, from 0 to 1. Missing when no worker reports a limit. |
| `lakana_scheduler_heartbeat_age_seconds` | | How long ago the worker with the scheduler role reported, in steps of 10 seconds. `+Inf` when no worker has the role. |
| `lakana_storage_reachable` | | 1 when the server that answers reaches the object storage of every environment it checks, 0 when it does not. |
| `lakana_recent_runs` | `status`: `succeeded`, `failed`, `cancelled` | Runs that ended in the last 10 minutes. |
| `lakana_recent_run_duration_seconds` | classes | How long they took, for those that started. |
| `lakana_recent_queries` | `status`: `succeeded`, `failed`, `cancelled` | Interactive queries that ended in the last 10 minutes. |
| `lakana_recent_query_failures` | `cause`: `not_found`, `permission_denied`, `result_too_large`, `out_of_memory`, `invalid_query`, `timeout`, `internal`, `worker_lost`, `unknown` | Those that failed, by why. |
| `lakana_recent_query_duration_seconds` | classes | How long they ran, without their wait, for those that started. |
| `lakana_recent_query_wait_seconds` | classes | How long they had waited for a worker, for those that started. |

**The two kinds of work.** `interactive` is a query that a person or a program sent, a table preview included.
`pipeline` is a task of a run, a deploy, a table's maintenance and a query that a task sent. They are the kinds that
[`LAKANA_WORKER__TAKES`](settings.md) names. A query of a running task counts as part of the task in
`lakana_work_running`.

**The causes** of a failed query are those of the REST API's `error_cause`. `not_found`, `permission_denied`,
`result_too_large` and `invalid_query` usually mean that the query was wrong. `timeout` and `out_of_memory` can be the
query or too small a limit. `worker_lost` and `internal` point at the instance. `unknown` is a cause that this release
does not know.

**The classes** of a duration are a gauge histogram: `<name>_bucket{le="30.0"}` is how many took 30 seconds or less, and
`le="+Inf"` is all of them. Queries have the classes 0.1, 0.5, 1, 5, 10, 30, 60, 300 and 600 seconds, runs 10, 30, 60,
300, 600, 1800, 3600, 7200 and 14400. There is no sum, because it would tell the exact duration of a single query.

## Why there are no counters

A counter has to grow for ever. Lakana deletes the rows of runs and queries together with their environment or
repository, and any of several servers may answer, so a total could go backwards. The metrics of the last 10 minutes
are right with any number of servers and after every restart. A scrape that fails loses nothing as long as another one
follows within 10 minutes.

- Do not use `rate()` or `increase()` on them.
- Add up a longer time in steps of 10 minutes, which do not overlap: `sum_over_time(lakana_recent_runs[1d:10m])`.

## Several servers and workers

Every number but one comes from the catalog database, so each server gives the same one, and it covers all workers on all
machines. Only `lakana_storage_reachable` is about the server that answers. Ask one address, or every server if you
want to know that each one works, and then take the `max` of a metric over the servers, not the `sum`.

A server reads the database at most once in 10 seconds, however many systems ask it. The numbers are up to that old,
and what ended is counted from the next full 10 seconds of the clock on.

## Who may read them

- **Off by default.** Without `LAKANA_METRICS__TOKEN` the server has no such address.
- **One token, for this alone.** The address answers `Authorization: Bearer <token>` with that token. No token of Lakana
  opens it, not even an administrator's, and the metrics token opens nothing else. Any other request is refused with
  `401` and recorded as a failed sign-in in the [audit log](../explanation/security.md#what-the-audit-log-records), with
  `credential` as `metrics`, at most as often per client address as
  `LAKANA_AUDIT__SIGN_IN_FAILURES_PER_IP_PER_MINUTE` says. A successful read is not recorded.
- **No names.** No table, person, project, job, environment, host, error text or version is in the answer.

What the numbers do tell whoever holds the token: when people work and pipelines run, how many workers there are, and
how much fails. On an instance with few people, a single query is visible as a count of 1 and by the class of its
duration, without who sent it or what it read. Ages and the 10 minutes are
counted in steps of 10 seconds, but the counts of what waits and runs now are live: they can show when it was sent to
within a few seconds, and more closely the more servers there are. Treat the token and the monitoring system's data as
internal.

## The answers

| Status | When |
|---|---|
| 200 | The metrics, as `application/openmetrics-text; version=1.0.0`. A client whose `Accept` header names `text/plain` and not OpenMetrics gets the older Prometheus text format with the same samples. |
| 401 | The token is missing or another one (`metrics_token_required`). |
| 404 or a page of the web interface | The metrics are off. The address answers like any address that does not exist. |
| 503 | The catalog database did not answer (`metrics_unavailable`). The monitoring system then reports the target as down; [`/readyz`](../how-to/instance-health.md#the-health-routes) says more. |

## What may change

The metrics are part of [the stability promise](stability.md#metrics). A name, its unit, its label and what it counts stay, the
10 minutes included. A release may add a metric, a value of a label or a class of a duration, so do not add up label values that
you do not know, and do not rely on the order.
