# Run several servers

Run two or more `lakana-server` processes behind a load balancer, so that the web interface, the CLI and the API
keep answering when one server stops or its machine is restarted. For more queries and tasks at once, add workers
instead, also on other machines: [Scaling workers](deploy-with-compose.md#scaling-workers),
[Run workers on several hosts](run-workers-on-several-hosts.md).

The Compose bundle starts one server, and that is enough for most teams. This page is for an operator who runs
the servers another way, or on several machines.

## What the servers share

- **One PostgreSQL database.** Accounts, sessions, tokens, rights, uploads in progress, runs and results are there,
  and every server reads them at each request. A token that is revoked, an account that is deactivated or a right
  that is taken away stops working on every server at its next request. No request has to go to the server the one
  before it went to.
- **One object store** for the tables and artifacts. A `file://` storage root works only when every server and every
  worker sees the same directory.
- **The same settings.** Give every server the same `LAKANA_*` environment, above all `LAKANA_DATABASE__URL`,
  `LAKANA_SECRETS__MASTER_KEY`, `LAKANA_UI__PUBLIC_URL`, `LAKANA_OIDC__*` and `LAKANA_TRUSTED_PROXIES`. A server
  with another master key cannot read the stored secrets.
- **Single sign-on above all.** Every server with the web interface needs the same `LAKANA_OIDC__*` settings and the
  same `LAKANA_UI__PUBLIC_URL`. Each records its issuer and its address for the whole instance when it starts, and the
  last one to start decides. If one server lacks the issuer, its start turns single sign-on off everywhere: nobody
  signs in through the provider, and linked people's passkeys work again, also those of somebody you blocked only at the
  provider. To repair it, correct that server's settings and start it again. A server with `LAKANA_UI__ENABLED=false` and
  no public address records neither.
- **The same release**, and clocks that agree (NTP). Links, sessions and tokens end by the server's clock.

SQLite is for one server. A second server on the same database file stops with a message that says to use PostgreSQL.

## Set it up

1. Run the migrations once: `lakana-server migrate`. Two at the same moment do no harm: the second waits.
2. Start the servers. They may start together: one of them creates the first administrator and the others wait for
   it. With `LAKANA_BOOTSTRAP__TOKEN_FILE`, only that server's machine gets the file.
3. Put the load balancer in front, with `LAKANA_UI__PUBLIC_URL` as its address.
4. Where Python tasks run as processes of the worker, set the workers' `LAKANA_RUN__SERVER_URL` to the balancer, so that
   tasks do not depend on one server. A task in a container reaches only the server its network holds; through a
   balancer this was not tried.

## What the load balancer must do

Everything in [A reverse proxy in front of the server](deploy-with-compose.md#a-reverse-proxy-in-front-of-the-server)
applies: body sizes, no buffering, and the browser's `Host` header. With several servers, also:

| Setting | Value | Why |
|---|---|---|
| Health check | `GET /healthz` of each server | It says that this server answers. `/readyz` says whether the whole instance can work: when no worker is alive or the storage is away, it answers 503 on every server, and the balancer would take all of them out. Use `/readyz` and the [metrics](watch-with-a-monitoring-system.md#with-several-servers) for monitoring. |
| Choice of server | any, such as round robin | No request depends on the one before it, so sticky sessions are not needed. |
| Time to wait for an answer | 10 minutes or more | A commit of many rows or the removal of a large artifact can take minutes. |
| Idle connections to a server | closed after less than 5 seconds, or not kept | A server closes a connection that was idle for 5 seconds. A balancer that keeps it longer now and then sends a request into a closed one and answers 502. |
| Sending a request again | only `GET`, or when the server could not be reached at all | Another request may already have been carried out. The SDK repeats by itself what is safe to repeat. |
| Client address | `X-Forwarded-For` and `X-Forwarded-Proto`, set by the balancer | List the balancer's own address in `LAKANA_TRUSTED_PROXIES` on every server, and nothing wider: whoever is listed can state any client address, and with it the address in the audit log and in the limits of the sign-in. Let the servers accept connections from the balancer and the workers only. |

With nginx, start from the example in [Exposing it](deploy-with-compose.md#exposing-it): name the servers in an
`upstream` block, let `proxy_pass` point at it, and set `proxy_request_buffering off`, `proxy_read_timeout 600s` and a
`client_max_body_size` as large as your largest artifact file. In the `upstream` block,
`keepalive_timeout 4s` closes idle connections in time. By default nginx also sends `PUT` and `DELETE` again to the
next server after an error or a time-out. `proxy_next_upstream off` stops that. A person whose request meets a server
that has just stopped then sees an error and tries again.

## When a server stops

- Requests it was answering are lost; the balancer sends the next ones to the others. Nobody has to sign in again.
- **A load in parts** (`lakana load` of a large file, `tables.begin_upload`) goes on: the parts that arrived are kept,
  and the SDK sends the lost one again.
- **A commit** it was writing is either there as a whole or not at all. Whoever asks another server hears
  `upload_commit_running` at first and, about two minutes later, `upload_outcome_unknown`. Look at the table's newest
  snapshot before you load again.
- Queries and runs are the workers' work and go on.

## Limits that count per server

Each server protects its own memory and connections, so with two servers these allow twice as much in all:

- API requests at work at once (`LAKANA_REQUESTS__MAX_CONCURRENT`), and the half of them that one account may have
- table appends, artifact files and history writes at once (`LAKANA_APPEND__MAX_CONCURRENT`,
  `LAKANA_APPEND__MAX_CONCURRENT_HISTORY`), the 32 downloads at once, and the half of each that one account may hold
- result pages and result files that are prepared at once
- how often one address or network may start a sign-in (`LAKANA_UI__PASSKEY_OPTIONS_PER_IP_PER_MINUTE`,
  `LAKANA_UI__PASSKEY_OPTIONS_PER_NETWORK_PER_MINUTE`)
- how often the database is read for the [metrics](../reference/metrics.md#several-servers-and-workers): once in 10 seconds
- how many refusals and sign-ins the audit log records (`LAKANA_AUDIT__DENIALS_PER_PRINCIPAL_PER_MINUTE`,
  `LAKANA_AUDIT__SIGN_IN_FAILURES_PER_IP_PER_MINUTE`, `LAKANA_AUDIT__SIGN_IN_WINDOW_MINUTES`)

These hold over all servers together: wrong codes of `lakana login --device`, open uploads of one account or
artifact, and queries of one person that run at once.

Two things of `lakana mcp serve --http` live in its own process: questions that wait for a person's answer, and sessions of
clients that speak an older version of the protocol. Run one of it, or keep each client on one.

## Connections to PostgreSQL

PostgreSQL accepts 100 connections unless you raise `max_connections`, and keeps 3 of them for its superuser. Count
what your instance may open:

| Process | At most | Usually |
|---|---|---|
| a server | `LAKANA_REQUESTS__MAX_CONCURRENT` + 5, so 25 | as many as requests ran at once so far, 25 at most |
| a worker | 15, and 1 for a moment while its container's health check runs, so 16 | about 5 |
| `lakana-server migrate`, a backup, your own `psql` | 1 or 2 each | |

`max_connections` should be at least **25 for each server, 16 for each worker, and 10** for the last row and the superuser. Two
servers and two workers need 92, which fits the 100. For two servers and eight workers, 188, set it to 200 and restart
PostgreSQL. Each connection takes a few MB of its memory. Or lower `LAKANA_REQUESTS__MAX_CONCURRENT`; requests then wait earlier.

When requests often wait although the processor has time left, raise `LAKANA_REQUESTS__MAX_CONCURRENT`. When the
processor is busy, more requests at once help nobody: add a server.

## PostgreSQL with a standby, or managed

- **Connect to the primary**, by a name or address that follows it after a failover. A read-only standby cannot serve
  Lakana.
- **Connect directly, or through a pooler in session mode.** Lakana holds locks for the length of a session, which a
  pooler in transaction mode breaks.
- **Prefer synchronous replication.** The database records which snapshot of a table is current. A failover that loses the last
  transactions takes tables back to an earlier snapshot, and brings back what was revoked in those moments: a token,
  a right, an account. After such a failover, check the last changes and load or run the last work again.
- **Back it up** as before: a standby repeats a mistake, a backup does not. See
  [Backups](deploy-with-compose.md#backups).

What happens while the database is away, and after it is back, was tried by stopping PostgreSQL for 8 and for 90 seconds
under two servers and a worker, not with a standby that takes over:

| Work | While the database is away | When it is back |
|---|---|---|
| Servers | `/healthz` answers 200, `/readyz` 503, and every other request fails with 500. | They answer within a second. Nothing has to be restarted. |
| Sign-ins and sessions | Fail. | Still valid. |
| A load in parts | The part that is being sent fails. | Send that part again, then commit; the earlier parts are kept. |
| A query of a person that was running | Goes on in the worker, but its result cannot be stored. | Ends as failed with `worker_lost`, also after a short outage. Run it again. |
| A task of a run | The same. | The task is tried again by itself, which counts as one of its `retries:`. |
| Workers | Claim nothing. | Work again within seconds. |

A write whose answer was lost in that moment may have been carried out. Look before you repeat it.

## What is still a single point of failure

- **The database.** Without it nothing works. Only a PostgreSQL that fails over by itself changes that.
- **The object store.** Reads and writes of tables need it.
- **The load balancer** itself.
- **The machine a worker runs on**, for the tasks it runs at that moment; another worker takes them over after about a
  minute.

## Upgrade

Two releases side by side are not supported, neither servers nor workers: a page of the interface asks for files
that only its own release has, and the tables of the database change. Stop all servers and workers, back up, run
`lakana-server migrate` once with the new release, then start all of them. Plan a short interruption. The rest is in
[Upgrade policy](../explanation/upgrades.md#what-every-upgrade-asks).
