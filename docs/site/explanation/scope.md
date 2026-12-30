# Scope and philosophy

This page explains what Lakana is for, what it deliberately does and does not do, and who it is
built for. It is the current statement of scope; the plan for getting there is in
[`roadmap.md`](roadmap.md). Both pages are living documents and change as decisions change.
If you already run SQL files on DuckDB, [Where Lakana fits, and why Apache Iceberg](where-lakana-fits.md)
says what Lakana adds to such a stack, what it lacks, and when to stay with what you have.

## What Lakana is

> Lakana is an open-source data lakehouse for small and medium teams: governed and reproducible
> by default, simple enough to run on one machine, professional enough to run an organisation's
> data platform. It covers analytics, data science and ML in SQL and Python, with code in git and
> every table, feature and model traceable to a commit. It runs anywhere containers run, on
> premises or in the cloud, and scales by adding workers, not by distributing queries.

A lakehouse keeps data as open table files on cheap storage and puts a catalog, access control
and a query engine on top. Lakana packages those parts, built on DuckDB, Apache Iceberg and
PostgreSQL, so that a small team gets them in one install instead of assembling them.

## Principles

- **Governed by default.** The catalog, row and column policies, secrets, audit and lineage come
  in one install. Nothing is an add-on you have to remember to turn on.
- **Reproducible.** Production runs only deployed, versioned code. You can always say which
  commit produced a table.
- **Two languages.** SQL and Python, nothing else.
- **What works, not what is possible.** One proven way to do each thing. A feature needs a clear
  user before it is built.
- **Easy to use.** Many of the teams Lakana is for have no senior data engineers. Every feature is
  designed for someone meeting it for the first time: sensible defaults, one obvious way, error
  messages that say what to do next.
- **Documentation is part of the product.** The docs must be good enough that such a team
  succeeds without outside help. A feature without its user documentation is not finished.
- **Usable by AI agents.** Lakana ships an MCP server before v1.0.0, so an agent can operate it
  under the same authorization and audit as a person.
- **Self-hosted and flexible.** A laptop, a single server, a cluster or a cloud account, with no
  dependence on a hosted service.
- **SQL transforms, Python at the edges.** Joins, filters and aggregations are SQL assets. Python
  is for getting data in and for end uses such as training and scoring.

## In scope

| Area | What Lakana covers |
|---|---|
| Analytics | SQL assets, incremental tables, lineage, governed queries |
| Data modelling | Medallion layers and Kimball-lite star schemas, the history write mode (`merge` shipped with ingestion in M6), translated metadata, measures as metadata, a metadata graph and a business glossary (milestone M8d, built after ingestion and before the web interface, #249) |
| Data science | Python assets, reproducible environments, exploration through the SDK (including from your own notebook) |
| ML | Training and batch scoring as assets, a model registry in the artifact store with pointers per environment, experiment tracking as tables, feature tables with point-in-time joins, A/B tests and drift (M8; see [Machine learning in Lakana](machine-learning.md)) |
| Operations | Runs, schedules, retries, audit, secrets, access policies, table and environment retention (0.17.0, #87), deploys from CI without a stored secret (0.18.0, #15), health checks and stable log codes (0.18.0, #205, #207), queries on DuckDB 2.0 with a hardened sandbox (0.19.0, #96), each Python task in a container of its own (0.20.0, #38), scheduled and incremental ingestion from files, SQL databases and REST APIs through named connections, each task reaching only the sources its asset declares (M6, #1) |

How the larger pieces are meant to work:

- **Ingestion.** A data source is a Python asset in git. Helpers in `lakana[assets]` cover files
  (S3, GCS, Azure, HTTPS and directories), SQL databases (PostgreSQL, SQLite and MariaDB) and
  REST APIs, and a load can replace, append or merge. More databases and SFTP follow after v1.0.0. For a
  quick start, `lakana load <file> <table>` loads a local file without writing code; it stays as a
  convenience for exploration and tests, and `lakana init --template` starts a project from a
  tested asset for each kind of source, or a whole star schema (`--template medallion`). An administrator registers a source's address
  and credentials once under a name in an environment (a named connection, #85); a Python asset
  declares the connections it uses, fetches their credentials at run time, and an ingestion task
  reaches only those (#308). Connections are managed through the CLI, the API and the web
  interface (the Connections screen). This is built (M6). The platform does not run connectors of its own: a connection
  is a named address and secret, and the asset's helper does the reading. Configuring a
  recurring load without writing an asset (no-code loads, #86) is an idea for after v1.0.0
  only.
- **Data modelling.** Lakana is opinionated about how tables are laid out: medallion layers (bronze,
  silver, gold) and Kimball-lite star schemas, with wide tables allowed where a star is too much.
  Model metadata sits in the asset header (#250), labels and descriptions can be translated with a
  main language (#251), and layer rules are opt-in, and enforced at every deploy once a project
  declares them (#252). The write mode `history` (SCD type 2) builds tables whose rows change
  (#253); `merge` (upsert) came earlier, with ingestion in M6, and a template and a guide start a
  new team (`lakana init --template medallion`, #254). A measure is metadata on a column, not a
  computed metric (#255). The metadata
  forms a graph with lineage, impact and join-path queries (#374), which the MCP server offers to
  agents, and a business glossary links terms to tables, columns and measures (#375). All of it
  comes before the web interface (epic #249), so that nobody builds projects on
  Lakana before the rules exist and the interface shows model metadata from its first version.
- **Data quality.** A check is a SQL file that must return no rows. It has one of three modes.
  `block` sets the table back to what it was before the run, and what reads it is not built.
  `warn` only reports. `keep` leaves the data, marks the table as kept and stops what reads it.
  A project default in `lakana.yaml`, `block` or `warn`, sets the mode of a check that names none, and the results
  are kept as a history. Checks stay at these three modes until v1.0.0; the checks generated from
  model metadata use them too. Table-health signals warn by default, through the notifications; a
  table can make one `block`, which fails the run and sets the table back like a blocking check; a signal never marks
  it kept. See [Check your data](../how-to/check-your-data.md) and
  [Notice a broken pipeline](../how-to/notice-a-broken-pipeline.md).
- **Model artifacts.** A Python asset can store a file or a directory, such as a trained model, as
  numbered versions tied to the commit of the run, and another asset reads it. Access follows the
  grants of tables: a grant on a namespace covers its models, and a row filter or column mask
  cannot apply to a file, so a model reveals what it was trained on to everyone who may read it.
  A version comes from a run; a person can also upload one, for testing, repair or a model that
  exists already, but Lakana is not a general file store. See
  [Artifacts: what they are and what they are not](artifacts.md). This is built (M5c2b). A
  **model** (M8) is an artifact whose versions record what they were trained on. Only a run of
  the asset that trains it stores a version, in a safe format by default (pickle only when the
  asset asks for it), and pointers such as `champion` name the version that scores in each
  environment. See [Machine learning in Lakana](machine-learning.md).
- **Experiment tracking.** Parameters, metrics and artifacts of each run are stored as ordinary
  tables and artifact versions, queryable in SQL and tied to the commit of the run. The model
  registry is the artifact store, with pointers such as `champion` set per environment in git,
  pinned versions, and params and metrics on each version (M8). Versions are compared in SQL, with
  `lakana model compare` and in the web interface's Models area.
- **Feature store.** Feature definitions are assets in git, stored as tables, with point-in-time
  correct joins for training. This is the offline half; a low-latency online store is not planned
  until a user needs one.
- **Sign-in.** Tokens for the CLI, the SDK and automation: an administrator issues one for a
  further user or a service account with the CLI, and a person makes their own on their account
  page in the web interface. For people, the web interface (M7) brings
  OpenID Connect (OIDC), or an invite link and a passkey for small teams that have no identity
  provider. No passwords.
- **Custom roles.** A team can define its own roles, named sets of actions, and grant them to its
  groups like a built-in role. They come before v1.0.0, in M10 (#443). This page promised a
  review of them for when M7 designed its access screens; that review is closed, and on
  2026-12-06 it brought them into scope.
- **Web interface.** Built (M7, 0.23.1) and on by default (`LAKANA_UI__ENABLED=false` turns it off): sign-in, the
  catalog and lineage, runs with logs and check results, deploys, a one-query SQL editor,
  administration of users, groups, grants, tokens and connections, loading a file, and a
  first-run tour. The remaining screens (#832) and the other follow-ups come in M11. It
  was built after ingestion (M6) and data modelling (M8d), because the
  first audience, teams without a senior data engineer, needs it and real sign-in from the start,
  and because it then shows model metadata from its first version. It was designed first (#66),
  before any screen, around what that audience needs, and the release-candidate phase checks it
  before v1.0.0. The interface (M7) is the project's first front-end code. It and sign-in are
  reviewed for security with the rest of Lakana in M10.
- **BI tools.** Before v1.0.0, a read-only SQL endpoint that speaks the PostgreSQL wire protocol,
  with a token as the password, and a tested list of tools. A BI tool that runs on a server
  connects with one stored identity, so a row filter could not apply to each viewer. The endpoint
  therefore refuses a service account on any table with a row filter or column mask; a dashboard
  on restricted data reads a table built for its audience. A person connecting with their own
  token gets their own filters and masks.
- **Scale.** DuckDB runs on a single node per worker. You scale by adding workers, also on more
  than one host ([Run workers on several hosts](../how-to/run-workers-on-several-hosts.md)). Kubernetes (Helm) support comes after v1.0.0. Each query runs in a process of
  its own that the worker can stop: the time limit is hard, a user can cancel a query, and on
  Linux a worker over its memory limit ends the largest query or Python task before it stops itself (M5c3a). A
  worker still runs one query at a time (several queries per worker, #81, come after v1.0.0).
  A worker takes interactive work (ad-hoc queries), pipeline work (deploys, tasks and table
  maintenance) or both, and one user runs only so many ad-hoc queries at once, so that one heavy
  user cannot take every worker; a query that waits for either reason says so (M5c3c). Each worker registers and sends a heartbeat. A query or a deploy whose worker is lost
  (killed, powered off, cut off from the database) is ended after about a minute and shows the
  cause `worker_lost`: nothing stays `RUNNING` for ever, and nothing is run again by itself. A
  write that had already been committed ends `SUCCEEDED`. The minute holds when another worker
  can take over the scheduler's role: PostgreSQL is asked to drop the connection of a worker
  that lost power or its network, which is expected to free the role within about a lease (`lakana scheduler
  status` shows who holds it). Every wait
  shows its reason (M5c3b).
- **Task isolation (shipped in 0.20.0).** Local mode runs tasks as processes of the worker; the
  Compose bundle runs each in a container of its own by default (`DockerRunner`, M7b), started by
  a launcher that alone holds the Docker socket. This isolates projects but shares the host's
  kernel. A protected environment runs Python tasks only in containers.

## Out of scope, by decision

These are choices, not gaps. Each keeps the platform small enough to understand and run.

- **Distributed query execution.** Compute is single-node per worker, which is what keeps
  Lakana simple to run and to reason about.
- **Real-time streaming.** No streaming or message-queue ingestion; Lakana works on batches.
- **AutoML and GPU scheduling.** These need a different kind of platform.
- **Hosting notebooks.** See the notebook rule below.
- **Languages other than SQL and Python.** Two languages keep the tooling and the lineage
  tractable.
- **A plugin ecosystem and registry.** One proven way beats many unvetted ones. An extension is
  a separate package that talks to Lakana only through the public REST API, like any other
  client, under the same authorization and audit. There is no plugin registry, no in-process
  plugin API, and no way for an extension to run code inside the server or the worker.
- **An online feature store.** See the feature store above.
- **A semantic or metrics layer, before v1.0.0.** Metrics definitions belong in your SQL assets.
  Declared measures (#255) and glossary terms (#375) are metadata on tables and columns: they
  describe, they do not compute. A layer that defines and computes KPIs (formulas, filters,
  allowed dimensions) is not built before v1.0.0; after it, it may be reconsidered as a scope
  change.

**Parked:** unstructured data, meaning governed volumes for files. It may return if teams need it.

## Postponed

**Model serving** is neither in nor out of scope yet. It will be discussed after v1.0.0.

## The notebook rule

The platform does not host or run notebooks. Production code lives in git as SQL and Python
files, so that what runs is reviewed, versioned and tested. This does not stop anyone from
exploring: you can use your own notebook, on your own machine, and reach Lakana through the SDK
under your own identity and the same policies as anyone else. What you build there becomes
production when it is committed to git and deployed.

## Who it is for

In order of priority:

1. **One person or a small team that is responsible for an organisation's data** and already
   works with git, SQL and Python: at a company, a start-up, a consultancy that builds for its
   clients, a research institute, or a department of a larger organisation. They want full
   control of their data platform and can run it themselves. This is who the documentation and
   the tutorials speak to first.
2. **Those who run Lakana for others:** a consultancy, a freelance data engineer, an IT service
   provider, an internal IT department or a computing centre that installs and operates an
   instance for people who use it but could not run it. An organisation without anyone who
   works with git and SQL is served this way, not directly.
3. **Individuals** who are experimenting with analytics, data science and ML and want a
   realistic place to start, and **teaching**: a platform a student can run on a laptop and
   read end to end.
4. **Also served:** academic teams and research groups; public-sector and regulated
   organisations with data-sovereignty requirements; and agencies.

The size of the organisation does not decide the fit; the skills of the people who run it do.
"Easy to use" therefore means easy for someone who knows SQL and git, not for someone who knows
neither. Lakana is an open-source project: it offers no support contract, and whoever operates
an instance, for themselves or for others, does so on their own account.

## Who it is not for

- Workloads at petabyte scale, or ones that need queries spread across many nodes.
- Teams that want a hosted service rather than running their own.
- R-first groups. They can still read the Iceberg tables directly with their own tools.
