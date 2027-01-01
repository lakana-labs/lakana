# Roadmap

This is a plan, not a promise. Order and content change as we learn. The issues and milestones
on GitHub are the source of detail; this page gives the shape. What Lakana is for, and what it
will not do, is in [`scope.md`](scope.md).

Releases before v1.0.0 may change the public surfaces. **v1.0.0 is the freeze of every public
surface (#966):** the REST API, the SDK's public names, the CLI's commands, flags, JSON output and exit
codes, the project files, the settings and their environment variables, the stored formats, the fields
of a job's `json` notification, the [deep links](../reference/deep-links.md) into the web interface and
the MCP tools. From v1.0.0 each of them is kept on the terms the
[REST API](../reference/rest-api.md#the-promise) has: a breaking change waits for a major release,
and what it removes is deprecated first ([The stability promise](../reference/stability.md) says
what that means for each surface). So breaking changes are made before v1.0.0, in M12. A
security fix that refuses something that should never have worked may still come in a minor
release, and its upgrade note says so.

## Done

Foundation, catalog, security, SDK and CLI (M0 to M4), materialisation (M5a), projects and
deploy (M5b) and the run engine (M5c1). Python assets (M5c2a) followed in 0.9.0.
The artifact store (M5c2b) followed in 0.11.0: a run stores a trained model
or another file as a numbered version tied to its commit, and another asset reads it. See
[Artifacts](../reference/artifacts.md).
Private package indexes and the delegation rule (M5c2c) are built in 0.12.0:
an administrator registers a package index, with a password if it needs one, and a project's
Python assets install their own packages from it. A git dependency is not supported: it is
refused with a message that says to publish it to an index. The permissions that hand out access,
manage groups and issue tokens now work only for the `ADMIN` role. See
[Use a private package index](../how-to/private-package-index.md) and the
[upgrade notes](upgrades.md#notes-for-0120).
The first half of M5c3 (M5c3a) is built too: every query runs in a process the worker can stop,
with a hard time limit, a cancel (`lakana query cancel`, or Ctrl-C) and a memory limit that ends one
query before it stops the worker. See [Stop a query](../how-to/stop-a-query.md).
The second half (M5c3b) is built as well, in 0.12.0: a query or a deploy can no
longer stay `RUNNING` when its worker is gone. Each worker registers and writes a heartbeat; the
platform ends what a lost worker held after about a minute, with the cause `worker_lost`, and a
write that was already committed ends `SUCCEEDED`. Every wait shows its reason (a `Waiting:` line
in the CLI, `waiting_for` in the SDK and the REST API), and `lakana query list` and `lakana worker
list` show what is queued and running and which workers are alive. See
[Why is my query or task waiting?](../how-to/why-is-it-waiting.md), [A worker that is
lost](../how-to/stop-a-query.md#a-worker-that-is-lost) and the [upgrade notes](upgrades.md#notes-for-0120).
The third part (M5c3c) is built too, in the same release, and with it the whole of M5c3: a
worker takes interactive work (ad-hoc queries), pipeline work (deploys, tasks and table
maintenance) or both, set with `LAKANA_WORKER__TAKES`, and the Compose bundle has two optional
services for them. One user runs only so many ad-hoc queries at once
(`LAKANA_QUERY_LIMITS__RUNNING_PER_PRINCIPAL`; by default one worker is kept for others once three
workers take ad-hoc queries). A query that waits for either reason says so: `no_worker_of_kind`
and `user_limit`. A worker still runs one query at a time; several queries per worker (#81) do not
come before v1.0.0, nor do lending idle workers from one kind of work to the other and choosing them by
a query's size (#951), and a wait reason for a deploy is issue #92. See [Separate workers for ad-hoc
queries and
pipelines](../how-to/deploy-with-compose.md#separate-workers-for-ad-hoc-queries-and-pipelines) and the
[upgrade notes](upgrades.md#workers-for-one-kind-of-work-and-a-limit-per-user).
The first part of M5d (M5d-a1) is built: a project keeps data quality checks under `checks/`, as
SQL files that return the rows that are wrong. A run counts them after it writes a table, keeps the
result, and a check that fails sets the table back to what it was before the run and stops the
assets that read it; a table built for the first time is left not published. A check can warn
instead, or keep (`on_failure: keep`): the failing data then stays in the table, marked as
kept, and nothing that reads it is built until its checks pass. A project sets the default for its
checks in `lakana.yaml`. The failing rows can be looked at with `lakana check rows`. See
[Check your data](../how-to/check-your-data.md), [Checks](../reference/checks.md) and the
[upgrade notes](upgrades.md#data-quality-checks).
Jobs and their triggers (M5d-b) are built too: a job is a named selection in `lakana.yaml` that
starts by hand, through the API from CI, or on a cron schedule in a time zone. A scheduled run
writes as a bound service account; a start that meets an active run waits, one start per job;
after downtime a job runs once, for the latest missed time. See
[Run a job on a schedule](../how-to/run-a-job-on-a-schedule.md) and the
[upgrade notes](upgrades.md#jobs-and-the-triggers-that-start-them).
Notifications (M5d-c) complete M5d: a job can name a webhook, and a run that fails, and the
first run that succeeds after it, send a message in `json`, `slack` or `teams` format. The worker
sends only to a public `https` address unless an operator allows a host, tries up to five times,
and never changes the run. See [Get told when a job fails](../how-to/get-told-when-a-job-fails.md)
and the [upgrade notes](upgrades.md#notifications-for-jobs). 

Housekeeping for data that is no longer wanted shipped in 0.17.0. A table, or every table of an
environment, can be given a retention and then expires (#87, PR #227), so that development tables
do not stay for ever; nothing expires unless a retention is set. A dropped table
keeps its files for an undo period (7 days by default) and then the worker deletes them; a
deleted environment's tables follow the same rule (#94, #213), and `lakana table undrop` and
`lakana env restore` bring them back until then. Every table's location is recorded before
anything is written, so files that never landed can be found and removed (#90), and
`lakana env orphaned-locations` lists and removes the directories left without a record (#229).
The audit log records when a manager views other people's queries or a table's readers, and
query text in other people's events needs `READ_QUERY_TEXT` (#88); a successful sign-in is written at most once per
credential and window (#217). Deploying from CI without a stored secret, through OIDC token
exchange (#15), was built in three parts that did not wait for the web interface: 0.17.0
verified a CI provider's ID token (#244); the exchange, trust rules and enforcement, and then
the client, how-tos and templates followed in 0.18.0.

0.18.0 shipped the rest of that work and the first operating and contract items. CI deploys
without a stored secret, through OIDC token exchange, from GitHub Actions and from GitLab CI
(#15 is complete: parts 2 and 3 are #247 and #258). `/readyz`, `lakana-worker healthcheck` and
stable log codes tell an operator whether an instance is ready and why not (#205, #207); disk use
is shown per environment and the worker's package cache trims itself (#206). The storage root
and the webhook allow-list are hardened (#231, #243, #260). The REST API is declared a versioned
contract with a CI schema check, and the promise starts at v1.0.0 (#7); routes carry
descriptions (#268). A guide and a tutorial show how to move SQL transformations (#61), and the
output blocks in the documentation are checked (#54). The next element was the move to DuckDB 2
(item 2 below).

0.19.0 (2026-10-22) moved query execution to DuckDB 2.0, a long-term-support release supported
until at least October 2027 (#96 is closed). A few SQL forms behave differently; see the
[notes for 0.19.0](upgrades.md). The query sandbox was hardened for DuckDB 2. A store
certificate that cannot be verified now fails at once with a message that says why (#277). The
next elements were M7b, task isolation (#38), then M6 and the public beta (M7c,
#33).

0.20.0 (2026-10-23) completed M7b, task isolation (#38 is closed). Each Python task runs in a
container of its own, started by a launcher that alone holds the Docker socket. An environment
build reaches only its package indexes, through an egress proxy. Two changes are breaking: the
Compose bundle uses the docker runner by default, and a protected environment runs Python tasks
only in containers. See [Run Python tasks in containers](../how-to/run-python-tasks-in-containers.md)
and the [notes for 0.20.0](upgrades.md#notes-for-0200). The next elements were the open
dependency updates and a batch of small issues, then M6 ingestion, M8d data modelling, M7 web
interface and sign-in, a small private test round on a hosted instance, M7c (the public beta,
#33), M8, M8b, M8c, M9, M10 and v1.0.0. The public beta was dropped on 2026-11-13 (see
[To v1.0.0](#to-v100)).

M6, ingestion (#1), shipped with 0.21.0 (see the
[notes for 0.21.0](upgrades.md#notes-for-0210)). An administrator registers
a source once per environment as a named connection (#85), and `lakana connection test` checks
its address and credentials; a Python asset declares the connections it reads, fetches their
credentials at run time (#23), and under the docker runner its task reaches exactly their
endpoints, through the egress proxy or a relay of its own (#308), trusting the operator's
certificate authority (#292). The helpers in `lakana[assets]` read files from directories, S3,
GCS, Azure and HTTPS (#26), PostgreSQL, SQLite, MariaDB and MySQL (#27) and REST APIs, with
OAuth2 (#28); assets replace, append or merge. `lakana load` loads a local file into bronze
(#29), and `lakana init --template` starts a project from a tested asset for files, SQL or REST,
with a recipe for SQL Server (#56), or from a whole star schema, `--template medallion` (#254).
M8d, data modelling (#249), shipped with 0.22.0 (see the
[notes for 0.22.0](upgrades.md#notes-for-0220)), and M7, the web interface and sign-in, with 0.23.1
(0.23.0 was tagged but never published; see the
[notes for 0.23.0](upgrades.md#notes-for-0230)). M8, machine learning (#13), was completed with
0.25.0 (see the [notes for 0.25.0](upgrades.md#notes-for-0250)). M12, the stable contract (#980),
was completed with 0.26.0, which collects most of its breaking changes (see the
[notes for 0.26.0](upgrades.md#notes-for-0260)). M8b, the tools for AI agents (#19),
was completed with 0.27.0 (see the [notes for 0.27.0](upgrades.md#notes-for-0270)). The first
parts of M9, performance, scale and operations (#11), came with 0.28.0 and 0.29.0 (see the notes
for [0.28.0](upgrades.md#notes-for-0280) and [0.29.0](upgrades.md#notes-for-0290)). The rest of M9 is next, then the first part of
M8c, M11, the second part of M8c, M10, M13 and the release candidates that lead to v1.0.0.

## To v1.0.0

The order up to v1.0.0 is: M6 ingestion (built), M8d data modelling (built), M7 web interface
and sign-in (built), M8 machine learning (built), M12 stable contract (built), M8b agents
(built), M9, M8c part 1, M11, M8c part 2, M10, M13, and then the release candidates. The plan was
changed on 2026-12-06:
M12 and M13 are new, M10 is now security only, and v1.0.0 comes later than planned before.
There is no public beta: the 0.x releases are on PyPI for anyone to try, but Lakana has no active
users yet, so a beta would add nothing. Development stays on 0.x until v1.0.0.
The dates are on the milestones on GitHub. The reasons for this order: the first audience, teams
without a senior data engineer, needs the web interface and real sign-in from the start; the
strict data-model rules (a declared kind, grain, key and references, with generated checks, #250)
should exist before anyone builds projects on Lakana; and the interface then shows model metadata
from its first version. Ingestion (M6) came first, after task isolation (M7b): a new team's first
job is getting its data in, so the ingestion helpers and named connections shipped before the web
interface.

1. **M5d, triggers, data quality checks and notifications (built).** Runs start by hand, on a schedule
   or through an API call. A check, a SQL file that must return no rows, can block, keep or
   warn, and a project can set the default in `lakana.yaml`; jobs start by hand, through the API
   or on a cron schedule (both built: see above). A job notifies a webhook when a run or a
   check fails and when it recovers (built). Triggers by other jobs or by events
   come after v1.0.0. Done when a failing check stops a downstream build, its result is kept, and the
   failure is announced.
2. **The move to DuckDB 2 (built, 0.19.0).** Lakana runs on DuckDB 2.0, a long-term-support
   release supported until at least October 2027. It was a migration, not a milestone, tracked in
   #96. The worker requires `duckdb>=2.0.1,<3`; what changed for SQL is in
   [Upgrade policy](upgrades.md).
3. **M7b, task isolation (built, 0.20.0).** Each Python task runs in a container of its own,
   started by a launcher that alone holds the Docker socket, so a task cannot read the worker's
   credentials or another project's environment. Its memory and CPU limits are enforced by the
   container runtime, and a stopped task leaves no process behind. An environment build reaches
   only its package indexes, through an egress proxy. The Compose bundle uses the docker runner
   by default, and a protected environment runs Python tasks only in containers. See
   [Run Python tasks in containers](../how-to/run-python-tasks-in-containers.md).
4. **M6, ingestion (built, 0.21.0).** An administrator registers a source once as a named connection (#85), per
   environment, with its address and credentials; a connection is managed through the CLI and the
   API, and in the web interface from M7. A Python asset declares the connections it uses in
   its header, and an ingestion task reaches only those connections and nothing else on the
   network (#308). Helpers in `lakana[assets]` read files (S3, GCS, Azure, HTTPS and
   directories), SQL databases (PostgreSQL, SQLite, MariaDB and MySQL) and REST APIs. The write modes
   are `replace`, `append` and `merge` (an upsert), and `history` (SCD type 2) from M8d, for SQL and Python assets. `lakana load` loads a local file into bronze, and stays as a convenience for exploration and tests. A
   connection is only a name for an address and a secret: Lakana runs no connectors, and the
   asset's helper does the reading. Done when a new team loads data from each kind of source
   with a short asset, merges a changing source into a table, or loads a local file with
   `lakana load`: the Compose smoke test runs the three templates on a schedule against a file
   directory, a PostgreSQL database and a REST API outside the stack, and every helper has a
   tested recipe.
5. **M8d, data modelling (built, 0.22.0; epic #249).** Decided on 2026-10-20; on 2026-10-24 it moved before the
    web interface, after M6 and before M7. Opinionated support for medallion layers (bronze, silver,
    gold) and Kimball-lite star schemas, with optional wide tables. The parts: model metadata in the
    asset header (#250); translated labels and descriptions with a main language (#251); layer
    rules, opt-in and enforced at deploy once declared (#252); the write mode `history` (SCD type 2)
    (#253); `merge` (upsert) came earlier, with M6; the template `medallion` and a guide, built
    (#254); and measures as metadata only, with no metrics layer (#255). Decided on 2026-10-28: the model metadata as a
    graph, with lineage, impact and join-path queries (#374), and a business glossary of terms
    linked to tables, columns and measures (#375). Done when a new team can start from the template,
    build a star schema with a history dimension, and see its layers and labels in the catalog.
6. **M7, web interface and sign-in (built, 0.23.1).** Comes after M8d, so the interface shows model
   metadata (kind, grain, key, references, layers and labels) from its first version. A web
   interface with OIDC sign-in, or an invite link and a passkey for teams without an identity
   provider. It shows the catalog, lineage, runs with logs and check results and deploys, and has a
   one-query SQL editor, administration of users, groups, grants, tokens and connections, loading a
   file, and a first-run tour. No file browser, dashboards or notebooks. The Compose bundle can set
   up a TLS proxy, because passkeys need HTTPS. Done when a new user can sign in and answer a
   question without the CLI. The interface and sign-in are reviewed for security with the rest of
   Lakana in M10. M7 is designed first (#66): a spec and its slices come before any screen, built
   around what the first audience needs. After M7 comes the rest of the plan; the release candidates
   test the interface with real teams before v1.0.0. The web interface ships with 0.23.1 and is on
   by default since 0.26.0 (`LAKANA_UI__ENABLED=false` turns it off).
7. **M8, ML (built).** Experiment tracking, the model registry, and the offline feature store, all
    queryable and tied to commits. The registry is the artifact store of M5c2b. It adds named
    pointers such as `champion`, pinned versions that a consumer can name, and metrics on a
    version, so a model can be traced to the exact code, data and parameters that produced it.
    Built: feature tables and training sets, batched inputs and outputs, and model versions with their
    training record, loaded by a scoring asset with exactly their features (`lakana.scoring_set`)
    and pinned by number; pointers such as `champion` and `challenger` per environment, set in
    git and moved by a deploy; a challenger scored in shadow beside the champion in the same run;
    `lakana.evaluate` and `lakana.compare`, which compute the usual metrics for comparing
    versions in the team's own tables; and drift: a table that opts in is profiled after each
    write and compared with its earlier loads, and each scoring run compares its features with
    the version's training data and its predictions with the version's earlier runs, with an
    alert when they moved (`lakana model drift list`); and A/B tests: a share of the entities is
    acted on with a challenger, started and ended by a commit and a deploy, with outcomes joined
    later by `lakana.outcome_set` and the groups compared with intervals by
    `lakana.compare_groups`; and the Models area of the web interface, which shows the models,
    their versions, pointers, drift and A/B tests, and compares versions on their metrics and on
    the outcome tables those two functions write; `lakana model compare`, which does the same on
    the command line; and a tutorial in two parts that walks the whole path, from features in gold
    to an A/B test, and runs end to end as M8's exit test; a safe model format for forecasting
    libraries (#978); and the run's own details for task code, as `ctx.run` (#979). See
    [Machine learning in Lakana](machine-learning.md) for why it is built this way.
8. **M12, stable contract (built).** The written stability promise for every public
    surface (#966), and every surface brought to it before v1.0.0. The first phase ran beside M8: the rules, reserved
    names, open value lists, the rule for a client and a server of different versions, and room
    kept for later features. The second phase came after M8 and shipped with 0.26.0: one shape for lists,
    with paging, a stable error code, the SDK and the CLI made consistent, settings names,
    deprecated forms removed, and the web interface on by default. The freeze
    check in M13 (#977) compares every surface with the promise once more.
9. **M8b, agents (built).** An MCP server so AI agents can operate Lakana under the same authorization
    and audit as a person. It is built on the SDK after M12, and its tools fall under the
    stability promise. The server exposes the graph queries of M8d (lineage, impact and
    join paths) as tools, runs on a person's own machine or, over HTTP, for several people with a
    token each, and changes something only when it is started with an option for it. Done when an
    agent can run a deploy and a query and both appear in the audit log under its own identity: an
    example of [Let an AI agent work with Lakana](../how-to/connect-an-ai-agent.md) shows it. Agents that can
    only sign in with OAuth come in a later release.
10. **M9, performance, scale and operations.** Measured query performance under load, and
    workers that run on more than one host. The benchmarks set the final default limits. It also
    makes Lakana easier to operate: several server processes (#392), a bounded scratch area per
    worker that a query can spill to (#82), a fix of how the worker's memory limit picks what to
    end (#84), a metrics endpoint (#47), upgrades of running instances (#161), usage
    collection, the first part of #955, and compaction, which merges the small files that frequent loads
    leave in a table (#952). Done when a benchmark suite runs in CI, the limits and
    defaults are documented, and the benchmarks show no regression against the baseline.
11. **M8c, BI tools, part 1.** A read-only governed SQL endpoint over the PostgreSQL wire protocol, with
    a token as the password. A service account is refused on a table that has a row filter or
    column mask; a dashboard on restricted data reads a table built for its audience. This part
    covers Apache Superset, LibreOffice and Power BI. Done when each of the three connects and sees
    only what its identity may. It comes after M9 since 2026-12-27, and queries through this
    endpoint then join M9's benchmark suite. M8c is in two parts since 2026-12-31, so that the test
    round of M11 can include dashboards.
12. **M11, ease of use.** A critical review of the web interface, the CLI and the SDK, then a
    private, closed test round: test users the maintainer picks work through realistic tasks on a
    hosted instance and answer a structured questionnaire, and give free feedback. The findings,
    ranked by how many people they hit and how badly, are worked through in all three, and part of
    the group tries the tasks again. It also takes the remaining screens (#832) and every other
    follow-up of the web interface. It is the last window for renames, which follow M12's rules.
    Comes before M10 and M13, so the security audit and the documentation pass cover the final
    product (#884). Done when every finding is fixed or ruled out with a reason and the repeated
    tasks are easier.
13. **M8c, BI tools, part 2.** More BI and spreadsheet tools on the same endpoint, and storage
    credentials for external engines at table level (#5). Done when each added tool passes the
    checks of part 1, and an external engine reads a table it was granted and no other.
14. **M10, security.** Security features first, custom roles (#443) among them, then the full
    security audit of the final product, with the sign-in guides checked against real identity
    providers. Done when every finding of the audit is fixed or ruled out with a reason.
15. **M13, release readiness.** The final documentation pass and tutorials, the upgrade and
    backup documentation, the support policy (#400), and the freeze check, which compares every
    public surface with the stability promise (#977). Done when the first release candidate can be
    tagged.
16. **Release candidates, then v1.0.0.** The last step before v1.0.0: 1.0.0-rcN, published as
    pre-releases on PyPI and tested on real work by two or three friendly teams. It checks ease
    of use and the documentation before every public surface is frozen at v1.0.0.
    It is testing only, with no scope decisions (those are made in M11); findings are fixed in the
    next release candidate.
    Done when a release candidate has no open findings and v1.0.0 is tagged.

## After v1.0.0

This is the planned order. It has no dates yet, and what teams ask for can change it.

1. **Settling in.** Fixes from the first teams that use v1.0.0, and a check that a public item is removed only
   after it was deprecated for long enough (#1011).
2. **Dashboards as code**, with a small set of charts and a library of templates (#1231). Each viewer sees only
   what their rights allow. Sharing with people outside Lakana follows as a second step.
3. **Spatial data** (#334): a geometry type, spatial SQL and spatial ingestion, and Iceberg geometry columns.
4. **Larger workloads.** Partitioning and a sort order declared for a table (#952), worker classes and worker
   pools (#948, #951), several queries at once in one worker (#81), one asset as parallel tasks (#949), and
   large aggregations in two steps (#950).
5. **Operations.** Kubernetes and a Helm chart (#34), upgrades without downtime (#1214), and quotas and rate
   limits (#399, #396).
6. **Trust in data.** Data contracts: the schema, freshness and checks a published table promises its consumers
   (#41). Publishing a table only after its checks pass (#98), classification tags that drive masks (#397), and a
   business ontology (#947).
7. **Extensions.** Optional packages on the public SDK (#336), first for forecasting (#337) and optimization
   (#338), then the loop from a recommendation to a traceable decision (#965).
8. **Costs.** Estimated costs and possible savings per environment, project, asset and table (#955).
9. **More connections.** More databases for ingestion, starting with the ones teams ask for most (#30), SFTP
   (#40), cloud file-sharing services (#4), recurring loads without code (#86), and Arrow Flight SQL for Python, R
   and other clients (#36). Nothing no-code is in scope up to v1.0.0.
10. **Model serving**, starting with a discussion of whether and how (#24).

## Out of scope

Distributed query execution, real-time streaming, AutoML and GPU scheduling, hosting notebooks,
languages other than SQL and Python, a plugin ecosystem and registry, an online
feature store and a semantic layer. The reasons are in [`scope.md`](scope.md). Unstructured data
is parked.
