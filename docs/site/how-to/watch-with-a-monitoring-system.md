# Watch Lakana with a monitoring system

Let Prometheus, or another system that reads the same format, ask your instance every few seconds how much work
waits, whether the workers are alive and what fails, and send an alert when something is wrong. This page is for the
person who runs the instance.

You need a running instance of your own ([Deploying with Compose](deploy-with-compose.md)) and a monitoring system
that reads the OpenMetrics or the Prometheus text format. Lakana does not bring one. The configuration below was
tried with Prometheus 3.5.

The metrics are off until you set a token. What each one means is in [Metrics](../reference/metrics.md).

## Switch the metrics on

1. Make a token. Use it for nothing else:

    <!-- source: docs/examples/watch-with-metrics/run.sh#token -->
    ```bash
    openssl rand -hex 32
    ```

2. Add it to the `.env` file of the bundle, in place of `TOKEN`. The server does not start with the word `TOKEN`:

    <!-- source: docs/examples/metrics.env -->
    ```ini
    LAKANA_METRICS__TOKEN='TOKEN'
    ```

3. The bundle does not hand this setting to the server by itself. Add one line to the service `server` in
    `compose.yaml`:

    <!-- source: docs/examples/metrics-compose.yaml -->
    ```yaml
    services:
      server:
        # ... (image, command and the rest unchanged)
        environment:
          # ... (every entry that is there, unchanged)
          LAKANA_METRICS__TOKEN: ${LAKANA_METRICS__TOKEN:-}
    ```

4. Start the bundle again. Only the server gets the token:

    <!-- source: docs/examples/compose-restore.sh#restore-start -->
    ```bash
    docker compose up -d --wait
    ```

An instance without Compose needs the variable `LAKANA_METRICS__TOKEN` in the environment of `lakana-server`. A token
that is shorter than 32 characters, or that is another secret in the server's settings, such as the database
password, stops the server at the start with a message.

To see the answer, put the same token into a file that only you can read, here `~/lakana-metrics-token`. `$URL` is
the address of your instance:

<!-- source: docs/examples/watch-with-metrics/run.sh#read -->
```bash
printf 'Authorization: Bearer %s\n' "$(cat ~/lakana-metrics-token)" | curl -s -H @- "$URL/metrics"
```

It prints one block per metric and ends with `# EOF`.

## Let Prometheus read them

Save the token as `lakana-metrics-token` beside `prometheus.yml`, without a line of anything else and readable only for
the account that Prometheus runs as. Then add the job `lakana` with the address of your instance:

<!-- source: docs/examples/metrics-prometheus.yml -->
```yaml
global:
  scrape_interval: 15s
  evaluation_interval: 15s

rule_files:
  - lakana-alerts.yml

scrape_configs:
  - job_name: lakana
    scheme: https
    authorization:
      credentials_file: lakana-metrics-token
    static_configs:
      - targets: ["lakana.example.com"]
```

If Prometheus runs on the same machine and the bundle has no proxy in front, use `scheme: http` and the address the
bundle publishes, such as `127.0.0.1:8000`. Over a network, use `https` only: the token travels with every request.

Under **Status → Target health** the job `lakana` shows **UP**. If it does not:

| Prometheus says | Reason |
|---|---|
| `401` | The token in the file is not the one the server has. |
| `404`, or that it got `text/html` | The metrics are off: the server does not have the setting. Look at steps 2 to 4 again. |
| `503` | The server does not reach its database, or the database is too slow. The log of the server says more. |

## Get alerts

Start with these. Save them as `lakana-alerts.yml` beside `prometheus.yml`, and change the limits to what is normal
for you:

<!-- source: docs/examples/metrics-alerts.yml -->
```yaml
groups:
  - name: lakana
    rules:
      - alert: LakanaDown
        expr: up{job="lakana"} == 0
        for: 2m
        annotations:
          summary: The server or its database does not answer, or the metrics token is wrong.
      - alert: LakanaStorageUnreachable
        expr: lakana_storage_reachable == 0
        for: 2m
        annotations:
          summary: The server does not reach the object storage.
      - alert: LakanaNoWorker
        expr: lakana_worker_slots == 0
        for: 2m
        annotations:
          summary: No worker takes {{ $labels.kind }} work.
      - alert: LakanaWorkerLost
        expr: lakana_workers{state="lost"} > 0
        for: 2m
        annotations:
          summary: "Workers that stopped reporting: {{ $value }}."
      - alert: LakanaSchedulerSilent
        expr: lakana_scheduler_heartbeat_age_seconds > 120
        for: 2m
        annotations:
          summary: No worker does the scheduler's work, so no scheduled job starts.
      - alert: LakanaWorkerMemoryHigh
        expr: lakana_worker_memory_highest_ratio >= 0.9
        for: 10m
        annotations:
          summary: A worker is close to its memory limit and may end its largest query or task.
      - alert: LakanaWorkWaits
        expr: lakana_work_oldest_wait_seconds > 600
        for: 5m
        annotations:
          summary: "{{ $labels.kind }} work has waited for {{ $value | humanizeDuration }}."
      - alert: LakanaRunFailed
        expr: lakana_recent_runs{status="failed"} > 0
        annotations:
          summary: "Runs that failed in the last 10 minutes: {{ $value }}."
      - alert: LakanaQueriesFailInside
        expr: lakana_recent_query_failures{cause=~"internal|worker_lost"} > 0
        annotations:
          summary: "Queries that failed because of the instance: {{ $value }} ({{ $labels.cause }})."
```

How Prometheus sends an alert to people is a matter of its Alertmanager, not of Lakana.

- **`LakanaWorkWaits` can be harmless.** A query also waits when its person already runs as many as one person
  may. [Why is my query or task waiting?](why-is-it-waiting.md) tells one from the other.
- **`LakanaRunFailed` says that a run failed, not which.** The names stay in Lakana: look at
  **Runs**, or [let the job tell you](get-told-when-a-job-fails.md).
- **Disks are not in the metrics.** Watch the disks of the machines with your monitoring system's own agent
  ([Disk use](instance-health.md#disk-use)).

## Questions to ask

| Question | Query |
|---|---|
| How many queries failed today? | `sum_over_time(lakana_recent_queries{status="failed"}[1d:10m])` |
| Under how many seconds do 95 % of the queries stay? | `histogram_quantile(0.95, lakana_recent_query_duration_seconds_bucket)` |
| Are all slots for people's queries busy? | `lakana_work_running{kind="interactive"} >= lakana_worker_slots{kind="interactive"}` |

What ended is counted over the last 10 minutes, so do not use `rate()` or `increase()`:
[Why there are no counters](../reference/metrics.md#why-there-are-no-counters).

## With several servers

Every server gives the same numbers about the instance. Give all of them the same token, and let Prometheus ask the
load balancer. To see that each server works, list them all under `targets` instead, take the `max` of a
metric over them, and never the `sum`.

Workers on other machines are in the numbers already. Nothing has to be opened on their machines.

## Change the token, or switch the metrics off

Change the token in `.env` and in the file of Prometheus, then start the bundle again. The old token stops working when
the server has restarted, and until both sides have the new one, scrapes fail.

To switch the metrics off, remove the line from `.env` and start the bundle again.

## Who learns what

The answer has no name of a table, a person, a project or an environment. It does tell when people work, how much
they run and how much of it fails, and on an instance with few people that can point at one of them. Times are in
steps of 10 seconds, but the counts of current work can show when a query was sent to within a few seconds. Keep the
token and the monitoring system's data as internal as the instance itself:
[Who may read them](../reference/metrics.md#who-may-read-them).

If nobody outside needs the address, let your reverse proxy refuse `/metrics` from anywhere but the monitoring
system.
