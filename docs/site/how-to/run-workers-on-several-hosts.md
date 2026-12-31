# Run workers on several hosts

Add a second machine whose workers take queries and tasks from the same instance, when the first machine has no
memory or processor left for another worker. While it has room, start more workers there instead:
[Scaling workers](deploy-with-compose.md#scaling-workers).

**One query runs on one worker, and so does one task.** Lakana does not spread a query over machines. A second
machine lets more work run at the same time; it does not make one query faster, and a query still has to fit
into the memory and the scratch disk of one worker. Kubernetes is not supported.

Nobody assigns work to a machine. Every worker asks the database for the next query, deploy or task that it may
take, and one of them, whichever, also starts the schedules. If that one stops, another takes over.

## What the workers share

| Shared by all | Why |
|---|---|
| One PostgreSQL database | The queue, the leases and the list of workers are there. |
| One object store | Tables, results and task logs. Even `SELECT 1` stores its result there. A `file://` storage root does not work: each machine would write to its own disk. |
| The address of the object store | An environment stores its `s3.endpoint` once, so every machine must reach the store by that same name. |
| `LAKANA_SECRETS__MASTER_KEY` | With another key a worker cannot read the stored secrets. It starts, says so in its log, and fails what needs a secret. |
| The other `LAKANA_*` settings, such as `LAKANA_RUN__*`, `LAKANA_QUERY_LIMITS__*` and `LAKANA_GIT__*` | The worker that starts the schedules also cleans up, with its own settings. With different ones, the result depends on which worker that is. |
| The release | Two releases side by side are not supported. |
| The time | Let NTP set the clock. A worker signs its requests to the store with its own clock, and a task's access ends by it. Leases and schedules use the database's clock. |

## What stays on each machine

- **The scratch directory** (`LAKANA_QUERY_LIMITS__TEMP_DIRECTORY`), **the cache of Python environments** and **the
  working directories of tasks.** Use a local disk, never a network drive. Workers on two machines must not share them.
- **The container launcher and its Docker socket.** It starts containers on its own machine only.
- **The log.** Look at the machine whose worker did the work. Logs of tasks are in the object store, and the web interface
  shows them wherever the task ran.
- **Directories.** A repository of kind `local`, and a directory a task reads files from, must exist under the same
  path on every machine whose workers may take that work. Use a Git server instead of a `local` repository.

Each machine, or container, needs a host name of its own. The health check of a worker looks for a sign of
life from its host name, so two machines with the same name hide each other's failure. Containers get a random
name, which is fine.

## Which connections to allow

Every connection goes out from the worker. Nothing connects to a worker, so open no port on its machine.

| From the worker's machine to | Port | For |
|---|---|---|
| PostgreSQL | 5432 | always |
| The object store's S3 address | 443, or the store's own port | always |
| The Git server | 443 or 22 | deploys |
| Package indexes | 443 | building Python environments |
| The sources and webhooks your projects name | theirs | ingestion, notifications |
| `lakana-server` | its port | only if Python tasks run as processes of the worker (`LAKANA_RUN__RUNNER=local`) |

At PostgreSQL and at the object store, let in the addresses of the servers and of the worker machines, and
nobody else.

**Encrypt the way to the database and to the store.**

- **PostgreSQL:** end the database address with `?sslmode=verify-full`. Then every connection is encrypted, and the
  worker goes on only if the database shows a certificate for the name in the address. If a private authority
  signed that certificate, add `&sslrootcert=` and the path of the authority's PEM file. Set this whenever the
  database is on another machine, and give the servers the same address. Without `sslrootcert`, the connection
  trusts the file that `SSL_CERT_FILE` names or, where that is not set, the system's authorities. So write
  `sslrootcert` whenever `SSL_CERT_FILE` is set for the object store: otherwise the database is checked against the
  store's authority.
- **The object store:** use an `https` endpoint. If a private authority signed its certificate, the example below
  has two lines for it. The servers need the same two.
- **Or connect the machines through a VPN** such as WireGuard, which encrypts both.

**Trust a worker's machine as much as the server.** It holds the password of the database and the master key.
Whoever becomes root there can read every table and every secret, past all access rules. Do not add a machine that
other people administer or that runs other people's programs.

**Keep builds and tasks away from the database and the store.** Inside one bundle they cannot reach either. On another
machine both are ordinary network addresses, so list them in `LAKANA_LAUNCHER__EGRESS_REFUSED`: every address of the
database, of the object store and of each Lakana machine, in the local network and in the VPN, on **every** machine
that runs tasks, the first one too. The launcher cannot find them by itself: it has no network and does not know the
database's address. **Nothing tells you of an address you forgot:** builds and tasks can then reach it. An IPv4 entry
does not cover the same machine's IPv6 address, so list both. If an address can change, as with a managed database, list its whole subnet. A public cloud
store has too many addresses to list. What the setting does is in
[Addresses builds and tasks never reach](../reference/network-settings.md#addresses-builds-and-tasks-never-reach).

If a project reads its own data from the same database server or store through a connection, that connection
stops working. Give that data an address of its own.

## Add a machine for queries

You need Docker with Compose on the new machine, and a database and an object store that it can reach.

1. Make a directory and save
    [this file](https://github.com/lakana-labs/lakana/blob/main/docs/examples/workers-on-another-host.yaml) in it as
    `compose.yaml`. For queries it starts one service, `worker`:

    <!-- source: docs/examples/workers-on-another-host.yaml#queries -->
    ```yaml
      # Runs people's queries. It needs the database and the object store, nothing else.
      worker:
        image: ${LAKANA_IMAGE:?set it in .env, the same as the server's}
        command: ["lakana-worker"]
        stop_grace_period: 45s
        mem_limit: ${LAKANA_WORKER_MEMORY:-4g}
        memswap_limit: ${LAKANA_WORKER_MEMORY:-4g}
        environment:
          <<: *shared
          LAKANA_WORKER__TAKES: interactive
          LAKANA_QUERY_LIMITS__TEMP_DIRECTORY: /var/lib/lakana-scratch
        volumes:
          - ./certs:/certs:ro
          - query-scratch:/var/lib/lakana-scratch
        healthcheck: &worker-health
          test: ["CMD", "lakana-worker", "healthcheck"]
          interval: 10s
          timeout: 5s
          start_period: 30s
          retries: 3
        deploy:
          replicas: ${LAKANA_WORKERS:-1}
        restart: unless-stopped
    ```

    Its other services are for pipelines and stay off until you ask for them.

2. Save this as `.env` beside it, fill it in, and let only your account read it (mode 0600):

    <!-- source: docs/examples/workers-on-another-host.env -->
    ```ini
    # The same release as the server's.
    LAKANA_IMAGE='ghcr.io/lakana-labs/lakana:RELEASE'
    # The database, by the name its certificate has. sslrootcert is the file of the authorities to
    # trust: your own, or /etc/ssl/certs/ca-certificates.crt when a public one signed the certificate.
    # Write % and other special characters of the password percent-encoded.
    LAKANA_DATABASE__URL='postgresql+pg8000://lakana:PASSWORD@db.example.internal:5432/lakana?sslmode=verify-full&sslrootcert=/certs/db-ca.pem'
    # The same value as in the server's .env.
    LAKANA_SECRETS__MASTER_KEY='MASTER_KEY'
    # What no environment build and no Python task may reach: every address of the database, of the
    # object store and of each Lakana machine, this one too, in every network they are in. Here
    # 10.0.0.4 is the first machine, .5 the database, .6 this machine, .7 the store, and 10.8.0.0/24
    # a VPN between them.
    LAKANA_LAUNCHER__EGRESS_REFUSED='10.0.0.4,10.0.0.5,10.0.0.6,10.0.0.7,10.8.0.0/24'
    LAKANA_WORKERS='1'
    LAKANA_WORKER_MEMORY='4g'

    # Only for the profile `pipelines`:
    LAKANA_TASK_IMAGE='ghcr.io/lakana-labs/lakana-task:RELEASE'
    LAKANA_WORKERS_PIPELINE='1'
    ```

3. If a private authority signed the certificate of the database, put its certificate into `certs/db-ca.pem`. For
   the object store, put it into `certs/storage-ca.pem` and take the `#` away from the two lines at the top of
   `compose.yaml`. These files hold certificates only, no key.

4. Start it:

    <!-- source: docs/examples/workers-on-another-host.sh#start -->
    ```bash
    docker compose up -d --wait
    ```

The command returns when the worker has reported to the database. To add a worker on this machine later, raise
`LAKANA_WORKERS` and start again. Each may use `LAKANA_WORKER_MEMORY`, and all of them together must fit the machine.

Give this machine every other `LAKANA_*` setting that you changed for the **server or the workers** of the first one:
add them to the block `x-shared`. Leave out only what belongs to people who sign in or to the first machine itself:
`LAKANA_BOOTSTRAP__*`, `LAKANA_UI__*`, `LAKANA_OIDC__*`, `LAKANA_TRUSTED_PROXIES`, `LAKANA_PUBLISHED_*` and the
settings that the file sets already.

### When the first machine runs the Compose bundle

The bundle keeps PostgreSQL and SeaweedFS inside the machine and does not encrypt them. Connect the two machines
through a VPN, and publish both on the first machine's VPN address only, here `10.8.0.1`. Save this beside the
bundle's `compose.yaml` as `compose.override.yaml` and start the bundle again. If your VPN has other addresses, change
all three places: the two ports, and `10.8.0.0/24`, which must be the network of the VPN:

<!-- source: docs/examples/workers-on-another-host-first.yaml#override -->
```yaml
services:
  postgres:
    ports: ["10.8.0.1:5432:5432"]
  seaweedfs:
    ports: ["10.8.0.1:8333:8333"]
  launcher:
    environment:
      # Builds and tasks never reach the VPN, besides what .env lists.
      LAKANA_LAUNCHER__EGRESS_REFUSED: 10.8.0.0/24,${LAKANA_LAUNCHER__EGRESS_REFUSED:-}
```

Publish no other port of SeaweedFS, and never put a public address here. Why:
[Known gaps of the Compose bundle](../explanation/compose-known-gaps.md#the-grpc-port-of-the-seaweedfs-gateway).

**After a restart of the first machine**, Docker may start before the VPN. Then the address is not there yet, Docker
cannot publish the two ports, and PostgreSQL and SeaweedFS stay down: Docker does not try again, also not once the VPN
is up. To prevent that, let programs open an address that is still to come. Save this file and restart the machine
once:

<!-- source: docs/examples/workers-on-another-host-boot.conf -->
```ini
# /etc/sysctl.d/90-lakana-vpn.conf on the first machine
net.ipv4.ip_nonlocal_bind = 1
```

The setting holds for **every program on this machine**, not only for Docker. A service with a mistyped address then
starts and is unreachable, where it stopped with an error before, and any program may take an address and port that the
machine does not have yet. It covers IPv4 addresses only. To undo it, delete the file and run
`sudo sysctl -w net.ipv4.ip_nonlocal_bind=0`; Docker then has to start after the VPN again. Making Docker's
service start after the VPN's in systemd is the narrower way; we have not tried it.

If it has happened, start the bundle again when the VPN is up.

On the new machine, use `10.8.0.1` in the database address and leave out the `?` and all that follows,
because the VPN encrypts. The
bundle's environments name the store `seaweedfs`, so tell that name to the services `worker`,
`worker-pipeline` and `server`:

```yaml
services:
  worker:
    extra_hosts: ["seaweedfs:10.8.0.1"]
```

## Add deploys and pipelines

The same file has four more services: a worker that takes deploys and tasks, the launcher and the proxy that run
each Python task in a container of its own, and a `lakana-server`. A task's container can reach only the server on
its own machine, so this machine needs one. It publishes no port, and nobody signs in there. Leave its web interface
off, as the file does: then single sign-on stays as the first machine's server has set it. With the interface on and
no `LAKANA_OIDC__*` settings, it would turn single sign-on off for everybody. Set no `LAKANA_UI__PUBLIC_URL` here
either: it has the same effect.

<!-- source: docs/examples/workers-on-another-host.sh#pipelines -->
```bash
docker compose --profile pipelines up -d --wait
```

The launcher holds the Docker socket, which is root on this machine. What it isolates is in
[Run Python tasks in containers](run-python-tasks-in-containers.md).

## See that it works

<!-- source: docs/examples/workers-on-another-host.sh#look -->
```bash
lakana worker list
```

The list has a line for every worker of every machine. The new ones are `alive`. The first part of the id is the
host name; in a container it is the start of the container's id, which `docker ps` shows on its machine. Then run a
few queries at once and look again: `doing` shows which worker has one.

To hear when a worker of any machine is lost, let a monitoring system read the metrics from the server; the workers'
machines need nothing for it: [Watch Lakana with a monitoring system](watch-with-a-monitoring-system.md).

## Remove a machine

<!-- source: docs/examples/workers-on-another-host.sh#remove -->
```bash
docker compose --profile pipelines down
```

The workers take nothing new and have 20 seconds to finish (`LAKANA_RUN__DRAIN_GRACE_SECONDS`).

- **A task** that is not finished goes to another worker. This does not count as one of its `retries:`.
- **A query of a person** that is not finished fails and says that the worker is shutting down. Run it again.

So that long queries can finish, start the workers with a larger `LAKANA_RUN__DRAIN_GRACE_SECONDS`, and raise their
`stop_grace_period` by as much. If the machine dies instead, its tasks go to other workers after about a minute (`LAKANA_RUN__LEASE_SECONDS`), its queries end
as failed with `worker_lost`, and its workers stay in the list as `lost` for an hour.

Keep at least one worker for each kind of work elsewhere, or the work waits. The caches of the removed machine stay in
its Docker volumes until you delete them.

## Upgrade

1. On every other machine, stop everything with the command of [Remove a machine](#remove-a-machine). This also stops its
   `lakana-server`, which must not run during the migration.
2. Upgrade the first machine as [Upgrade policy](../explanation/upgrades.md#what-every-upgrade-asks) says, with a backup
   and the migration.
3. On the other machines, set the new `LAKANA_IMAGE` and `LAKANA_TASK_IMAGE`, compare `compose.yaml` with the new release's
   file, and start again.

Nothing stops a server or worker of the old release from starting, so do not forget a machine.

## When something is wrong

| What you see | Likely reason |
|---|---|
| The new worker is not in the list | It does not reach the database, or the certificate does not match. Its log says which, and it tries again by itself. |
| Some queries or tasks fail with "could not reach the storage of environment", others work | One machine does not reach the object store. It takes work all the same, because it cannot know before. The log of its worker has `event=storage_unreachable` and the host name. Stop that worker until the way is open. |
| The storage "refused the worker" on one machine only | Its clock is wrong. |
| "Unexpected error" with words of the store, such as that it is full | The store answered, so the way is open. The worker's log has the store's error code and the host name. |
| PostgreSQL and SeaweedFS of the first machine are down after a restart | See [When the first machine runs the Compose bundle](#when-the-first-machine-runs-the-compose-bundle). |
| The log says "has no usable master key" | `LAKANA_SECRETS__MASTER_KEY` is missing or malformed on that machine. |
| The log says "cannot read … of the … stored secrets" | `LAKANA_SECRETS__MASTER_KEY` differs from the server's. |
| A Python task fails with "Could not reach http://…" | `LAKANA_RUN__SERVER_URL` of that worker is not an address its tasks can reach. |
| A Python task fails with "this instance cannot run Python assets" | That worker takes pipeline work without the settings for Python. Give it the ones of `worker-pipeline`, or `LAKANA_WORKER__TAKES=interactive`. |
| A deploy fails on one machine: the repository is not there | It is of kind `local` and lies on the other machine. |

The log of all workers of a machine:

<!-- source: docs/examples/workers-on-another-host.sh#logs -->
```bash
docker compose --profile pipelines logs --since 1h
```
