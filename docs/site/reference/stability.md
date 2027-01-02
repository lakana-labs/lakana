# The stability promise

This page says which parts of Lakana you can build on, what Lakana promises about each of them
from v1.0.0, what counts as a breaking change, and how a removal is announced before it happens.
It covers every public surface: the REST API, the Python SDK, the command line, the project
files, the settings, the stored formats, the deep links of the web interface and the tools for AI
agents.

## When it applies

- **Before v1.0.0**, Lakana is at 0.x and a minor release (0.N.0) may break any of these
  surfaces, but only openly: the change is marked breaking, its `BREAKING CHANGE:` entry in the
  changelog says what changed and how to migrate, and the release's [upgrade
  notes](../explanation/upgrades.md) say what to do.
- **From v1.0.0**, a minor or a patch release never breaks a covered surface. A breaking change
  waits for the next major release, and what it removes is deprecated first
  ([Deprecations](#deprecations)).
- **An additive change can come in any release.** Build your code so that it keeps working when a
  surface grows ([What your code should allow for](#what-your-code-should-allow-for)).

## The surfaces it covers

| Surface | What is promised | Its reference |
|---|---|---|
| REST API | every route under `/api/` | [The REST API as a contract](rest-api.md) |
| Python SDK | the names the SDK reference documents | [Python SDK](sdk/index.md) |
| Command line | commands, options, `--output json` shapes and exit codes | [Command line](cli.md) |
| Project files | `lakana.yaml`, asset headers and decorators, checks, access files, templates | [Project layout](project-layout.md), [The access file](access-file.md) |
| Settings | every `LAKANA_*` setting and its environment variable name | [Settings](settings.md) |
| Stored formats | what Lakana writes that a client can read | [Stored names](stored-names.md) and below |
| Notifications | the fields of the message that a job sends in the `json` format, and its signature | [The fields of a json message](../how-to/get-told-when-a-job-fails.md#the-fields-of-a-json-message) |
| Deep links | the addresses of a table, a run, a query and a model version in the web interface | [Deep links](deep-links.md) |
| Tools for AI agents | the tools of `lakana mcp serve`, their parameters and the fields of their answers | [Tools for AI agents](mcp-tools.md) |
| Metrics | the metrics that a monitoring system reads from `/metrics` | [Metrics](metrics.md) |
| Usage records | the kinds and figures of `lakana usage list`, and what they count | [Usage records](usage.md) |

### REST API

The platform API, everything under `/api/`, on the terms of [The REST API as a
contract](rest-api.md): that page lists what counts as breaking and what counts as additive, and
how a deprecated route announces itself in its answers. The Iceberg REST catalog (`/v1/`) follows
the Apache Iceberg specification, not this page.

### Python SDK

**Promised:** the names the [SDK reference](sdk/index.md) documents. That is every name the
`lakana` package exports, the client with the resource objects reached through it and their
methods, the data classes those methods return and take (`lakana.types` exports every one), and
the documented modules
`lakana.errors`, `lakana.ml`, `lakana.assets` and `lakana.ingest` ([The ingest helpers](ingest.md)).
What an asset reads from its parameter `ctx` is promised too, as
[The asset's context](python-assets.md#the-assets-context) documents it; the class behind it is not.

**Not promised:**

- Other names in the modules `lakana.cli`, `lakana.runner`, `lakana.context` and
  `lakana.resources`. They are internal; reach the resources through the client.
- Names of `lakana.ml` and of the modules of `lakana.ingest` that the SDK reference does not
  list: each module promises the names in its `__all__`, the rest are its helpers.
- Building a data class by position. Build one by keyword (`ModelFeature(name="amount", type="BIGINT")`,
  not `ModelFeature("amount", "BIGINT")`): a new field may come in any position.
- Importing a data class from anywhere but the name the reference gives, `lakana.types.X` or
  `lakana.X`: the module it is defined in (`lakana._models`, `lakana.resources`) may change.

**Breaking:** a documented name, method, parameter or field is removed or renamed; a parameter
becomes required, changes position or changes its default; a method returns another type, or a
field may now be missing or of another type; an exception that was raised for a case is replaced
by one that is not a subclass of it.

**Additive:** a new name, method or data class; a new keyword-only parameter with a default; a new
field of a data class; a new exception class that is a subclass of the one raised before.

### Command line

**Promised:** the commands and sub-commands of the [command line reference](cli.md), their
arguments and options, the shape of what `--output json` prints on standard output, and the exit
codes.

**Breaking:** a command, argument or option is removed or renamed; an argument or option becomes
required, or its default changes; a key of the JSON output is removed or its value changes type;
a situation exits with another code than before.

**Additive:** a new command or option; a new key in the JSON output; a new exit code for a
situation that had none of its own.

Table output and messages are text for people and may change in any release; read `--output
json` in a script.

### Project files

**Promised:** what Lakana reads from a project and writes into one: `lakana.yaml`, the header of
an asset and the decorators of a Python asset and check files (read by a deploy), [the access
file](access-file.md) (read by `lakana access apply`) and the templates `lakana init` writes.

**Breaking:** a key, a value or a file that Lakana accepted is refused or means something else; a
default changes; a template is removed or renamed.

**Additive:** a new optional key or value (so the default of a section may gain a key, every
key it had keeping its value); a new kind of project file, read only when `lakana.yaml` asks for
it ([Reserved for Lakana](#reserved-for-lakana)).

### Settings

**Promised:** every setting on the [settings reference](settings.md), by its environment variable
name, its type, its accepted values and its default.

**Breaking:** a setting is removed or renamed; it accepts less than before; its default changes in
a way that changes what an instance does.

**Additive:** a new setting whose default keeps the behaviour of an instance that does not set it.

Each setting has one name, used everywhere, and the web interface is on by default
(`LAKANA_UI__ENABLED=false` turns it off). A name that Lakana no longer reads stops the start of
every process, with a text that names the new one ([Upgrade policy](../explanation/upgrades.md)).

### Stored formats

**Promised:** what Lakana writes that a client or another engine can read: table properties named
`lakana.*` and the `lakana.*` entries of a snapshot's summary (all of them are in [Stored
names](stored-names.md)), the columns Lakana adds to a [history table](history.md) and the catalog
rows a client sees. A release reads what an earlier release of the same major version wrote.

The columns of a history table keep their names (`<table>_key`, `valid_from`, `valid_to`,
`is_current`), without a prefix.

**Breaking:** such a name is renamed or removed, or its value means something else; a release can
no longer read what an earlier one of the same major version wrote.

**Additive:** a new `lakana.*` table property or summary entry, a new column that Lakana adds to a
table, a new field in a catalog row, a new [column type](#open-lists), and a higher Iceberg format version of a
table that has a column of a type which needs it.

A column may be listed as `binary` only because Lakana does not support its real type yet, such as a
geometry in an external Parquet file or in the result of a SQL asset. When a later release supports
that type, the column may get it, and this counts as additive too. A column whose real type is
`binary` keeps it.

A table's Iceberg format version is not part of the promise. A later release may write a table in a
higher version than 2 when one of its columns has a type that version 2 does not have, such as a
geometry. An engine that reads the table through the Iceberg REST catalog must then support that
version.

**The layout of the data is not promised**, so that it can get better in any release:

- How Lakana writes files: their size, compression, row groups, statistics, sort order and number,
  and the names and directories of a table's files. Read a table through the catalog, not by its
  paths.
- Lakana never replaces a partition spec or a sort order that you declared with one of its own, and it
  keeps both in the table's metadata. What its writes do with them today: an append that a
  client sends in one request, or a merge, files its rows by the partition spec. A replace is refused
  for a partitioned table, and so are an append sent in parts (`client.tables.begin_upload`, or a Python
  asset that yields its rows) and an SQL asset that replaces or appends. No write sorts its rows by a declared sort order. A
  later release may follow a declared layout further; that is additive.
- Lakana may commit a snapshot that rewrites a table's files and changes no row. Its operation is
  `replace` and its summary has the entry `lakana.compaction` ([Stored names](stored-names.md)). A
  program that reads what changed between two snapshots must skip it; one that compares snapshot ids
  to notice new data sees a new id although no row changed.
- A layout that Lakana chooses by itself never raises the peak memory of a write beyond the write's
  limit.

**The folders of the artifact store are internal** (`artifacts/...` in an environment's storage).
Read an artifact or a model through the API, the SDK or the command line. The store's layout may
change in any release; a release still reads what an earlier one stored.

**Statistics that Lakana computes about a table are never stored as `lakana.*` properties.** If
Lakana stores some with a table one day, they go into Iceberg's own place for them, a Puffin file.

**The key you declare for a table is not written as Iceberg identifier fields.** Iceberg allows
them only on columns that cannot be null, which the result of an SQL asset does not guarantee. A
later release may write them; that is additive.

### Notifications

**Promised:** the message that a job's `notify:` sends to another program, in the `json` format and for
every event: each field that [its page](../how-to/get-told-when-a-job-fails.md#the-fields-of-a-json-message)
lists keeps its name, its type, its meaning and the messages it is in. So do the headers
`X-Lakana-Signature` and `X-Lakana-Timestamp` of a signed message, and [the way the signature is
computed](../how-to/get-told-when-a-job-fails.md#check-a-signature).

**Breaking:** such a field is renamed or removed, or its type or meaning changes; one of the two
headers is renamed, or a receiver that checks the signature as described refuses the message. Only a
breaking change raises `version`.

**Additive:** a new field, a new event, a new value of `event`, `status`, `trigger`,
`signal`, `state` or `kind` ([Open lists](#open-lists)).

**Not promised:**

- The words of `alert`, which are for a person, and which command `command` names.
- The text and the layout of a message in the `slack` and `teams` formats. They are for people to read.

### Deep links

**Promised:** the four addresses in the web interface that [Deep links](deep-links.md) lists, with
their parameters, so that another system can link to a table, a run, a query and a model version.

**Breaking:** one of them leads somewhere else or nowhere, or one of its parameters is renamed,
moved or read in another way.

**Additive:** a new address on that page; an optional part that an address did not have.

### Tools for AI agents

**Promised:** the tools that [Tools for AI agents](mcp-tools.md) lists, their parameters, the fields
of their answers, the fields and codes of an error, that a tool which only reads stays so, which
tools and fields `--metadata-only` leaves out, and which of the tools need `--allow` and with which
value.

**Breaking:** a tool, a parameter or a field of an answer is renamed or removed; a parameter becomes
required, accepts less or gets another default; a field may hold another type than before, `null`
included; a tool that only read may now change something; a tool
needs another value of `--allow` than before, or one where it needed none, or none where it needed one;
with `--metadata-only`, a tool is no longer
offered, or a tool or a field that was left out now reaches the agent.

**Additive:** a new tool, also one that a value of `--allow` offers, an optional parameter, a new field of
an answer ([open
lists](#open-lists) apply to its values too), a parameter that accepts more, a field that
`--metadata-only` now leaves empty too.

**Not promised:** the titles and descriptions of the tools and the instructions the server gives an
agent, which are text for a model; the order in which the tools are listed; what `note` says; where
an answer that is too large is cut; the words of the question a person is asked; the Python module
`lakana.mcp`.

### Metrics

**Promised:** the address `/metrics`, that it is off until its token is set and opens with that token alone, and every
metric that [Metrics](metrics.md) lists: its name, unit and label, the values of the label, what it counts, and the
10 minutes of the `lakana_recent_` metrics.

**Breaking:** one of them is renamed, removed or counts something else; a class of a duration is removed; a metric that
was a gauge becomes a counter; the answer is no longer readable as OpenMetrics or, when asked for, as the Prometheus text
format.

**Additive:** a new metric; a new value of a label, such as a new cause of a failure; a new class of a duration.

**Not promised:** the help texts, the order, and how old the numbers may be (10 seconds today). No release adds a label or a
value that names something a person chose.

### Usage records

**Promised:** the kinds and the figures that [Usage records](usage.md) lists: the name, the unit and what each counts;
that a day is a day in UTC; that 13 whole months are kept; and that no record names a person.

**Breaking:** one of them is renamed, removed or counts something else; a shorter time is kept.

**Additive:** a new kind, a new figure, a new value of `by`.

**Not promised:** the figures themselves from one release to the next. Lakana may do the same work in less time or with
less memory, and may measure a figure more exactly: `memory_gib_seconds` is an upper bound and may get closer to the truth.
Nor how soon a figure appears, how often the workers store it, and how closely the kinds add up to
`measured_worker_seconds`.

## What is not covered

- **Text for people:** messages, the wording of errors, table output on the command line, and log
  lines. A log line's stable `event=<code>` ([Log events](log-events.md)) is covered; its wording is
  not.
- **Names that start with `_`,** in Python, in JSON and anywhere else.
- **The physical files inside a table:** Parquet settings, file sizes and the sort order Lakana
  chooses. Read a table through Iceberg, never by its files.
- **Every other address in the web interface,** and what its pages show.

## Security fixes

A change that refuses something that should never have worked may land in a minor release. The
release notes and the upgrade note name it. Lakana uses this narrowly; the rest of the promise is
unaffected.

## Deprecations

From v1.0.0, what is to be removed is deprecated first:

- **It keeps working** for at least two minor releases and at least three months, whichever is
  longer.
- **It is removed only in a major release.**
- **It is announced** in the changelog of the release that deprecates it and in its upgrade notes,
  with what to use instead.

Before v1.0.0 the same notice is given, but every deprecated form is removed before v1.0.0, so
that v1.0.0 starts without any. A deprecation made before v1.0.0 says "removed in 1.0.0".

### How a deprecation is announced

Besides the changelog and the upgrade notes, each surface says so where you meet the deprecated
form. Each notice names the day it was deprecated, the release it is removed in and what to use
instead, and the deprecated form keeps working until then.

| Surface | Where you see it |
|---|---|
| REST API | `deprecated: true` in the OpenAPI document, and the `Deprecation` and `Sunset` headers on every answer of a deprecated route ([Deprecations](rest-api.md#deprecations)) |
| Python SDK | a `DeprecationWarning` that names the method by its full path (such as `client.tables.get`) and points at the line of your code that called it; the [SDK reference](sdk/index.md) marks the name as deprecated |
| Command line | one line on standard error per deprecated command or option you typed, in table and JSON mode, for example `lakana: "repo add" is deprecated since 2026-12-24 and is removed in 1.0.0; use "repo create".` Standard output is unchanged, so `--output json` still parses. The old spelling is hidden from `--help`; the [command line reference](cli.md) lists it under the command |
| Project files | for a key of `lakana.yaml` (also when it is set under `environments.<name>`), of the `/* lakana */` header of an SQL asset or a check, or of a file under `translations/` or `glossary/`: a warning of the deploy and the dry run that names the file, the line, the key and what to write instead; the deploy succeeds. The decorators of Python assets, the access file and the templates of `lakana init` have no such warning; a deprecation there is announced in the changelog and the upgrade notes only |
| Notifications | the changelog, the upgrade notes and [the list of the fields](../how-to/get-told-when-a-job-fails.md#the-fields-of-a-json-message); a message has no notice of its own |
| Tools for AI agents | the description of the tool or the parameter, which the agent reads, and [their page](mcp-tools.md) |
| Metrics | the changelog, the upgrade notes and [their page](metrics.md); the deprecated metric is still answered beside its replacement |
| Usage records | as for the REST API, the Python SDK and the command line that answer them |
| Settings | a warning in the log of the server and the worker at start-up, with the code [`setting_deprecated`](log-events.md); the old environment variable is still read under the new name, which the [settings reference](settings.md) gives with the old one. If both names are set to different values, the process does not start and names both |

Python shows a `DeprecationWarning` only in code run as a script (`__main__`), in a test run, or
with `python -W default`. To find every deprecated call your program makes, run it with
`python -W error::DeprecationWarning`, which turns each into an error.

## Versions that work together

**The SDK and the command line against the server.** Every request of the SDK and the command
line names its version in the header `X-Lakana-Client-Version`. Only the major and minor version
count, so a patch release of either side passes both ways:

- **An older SDK or command line works against a newer server** of the same major version.
  Upgrade the server first. Before v1.0.0 a breaking release may need a newer client: with a server
  from 0.26 on, upgrade the clients together with it. It refuses a 0.25 client with a 400,
  `client_older_than_server`, whose message names the `lakana` to install. Clients up to 0.24 do not
  send the header, so they are not refused but fail with a Python error, such as a `TypeError`, when
  they read a list.
- **A newer SDK or command line against an older server is refused in words**, once its
  credential is checked and before the request does anything else: a 400 with the code `client_newer_than_server`, whose message names both versions
  and both ways out ("This lakana 1.5.0 needs a server running 1.5 or later, and this server
  runs 1.4.2. Upgrade the server, or install lakana 1.4 …"). The SDK raises
  `lakana.errors.ServerTooOld`; the command line exits 16.

A request without the header (the web interface, `curl`, another engine) is never refused, nor is
a development version on either side (`1.5.0.dev3+g1a2b3c4`), `GET /api/v1/info` (which tells a
client the server's version) or the Iceberg REST routes. Since the refusal names the server's
version, only a signed-in caller gets it: a request without a valid credential is answered 401
first, and a route that needs no credential (such as `/healthz`) never checks the client.

**A project's lock against the worker.** From v1.0.0 a project's `uv.lock` may name a `lakana`
of the worker's major version and any minor up to the worker's: a project locked to an older
`lakana` runs on a newer worker, and you lock it again when you want what a newer release adds.
A lock of a newer minor than the worker's, or of another major version, is refused at deploy,
naming both versions. A deploy also refuses an asset that needs a newer `lakana` than the lock's,
naming the release it needs ([Python assets](python-assets.md#what-a-deploy-checks)).

**The server and the worker** of one release belong together: upgrade them at the same time.

Before v1.0.0 the client check is the same, but a project's lock must name the instance's minor
version ([Upgrade
policy](../explanation/upgrades.md#what-every-minor-release-asks-of-projects-with-python-assets)).

## Reserved for Lakana

These names and values are kept for Lakana, so that later features can be added without breaking
your project:

- **Table names that end in two underscores and a word,** such as `x__params` or `y__decisions`:
  Lakana uses them for tables of its own. Names with `__` in the middle (`raw__orders_2024`) stay
  yours. A new table, view, external table, artifact or asset with such a name is refused with the
  code `name_reserved`, and the [REST API](rest-api.md) declares the rule as a `pattern` on each
  field that names a new table. A name like that created before the rule keeps working until
  1.0.0; the server lists each one at start-up with what to do: a table or view is renamed, an
  artifact stored under a new name and the old one dropped.
- **New kinds of project files.** A deploy today reads `lakana.yaml` and the folders `assets/`,
  `checks/`, `translations/` and `glossary/`, and ignores other top-level folders ([Other
  folders](project-layout.md#other-folders)). A later release reads a new kind of file, such as
  data contracts in `contracts/`, an ontology in `ontology/` or decision guardrails in
  `guardrails/`, only when `lakana.yaml` asks for it, so a folder of your own never changes what a
  deploy does.
- **Template names.** Templates of `lakana init` with a bare word as name (`python`) are Lakana's.
  A name with `:` or `/` is kept for templates that come from extensions; `lakana init --template`
  refuses one in words until they exist.
- **Role names.** The bare role names, the five built-in roles of today and any built-in role
  added later, are Lakana's. A custom role will always carry a prefix with `:`, such as
  `team:auditor`; [the access file](access-file.md#grants) refuses such a role in words until
  custom roles exist. A built-in role's permissions only ever grow.
- **Table states.** The `state` of a table (`published`, `not_published` or `kept` today) is an
  [open list](#open-lists): a later release may add states, for example for a table that is
  written, checked and published in separate steps.
- **`429 Too Many Requests` with `Retry-After`** may be the answer of any route of the REST API.
  Every route documents it. Today the sign-in routes answer it, and the routes that limit what one
  person does at once (result pages and files, picture uploads, repository checks, open table
  uploads); a later release may add limits to other routes, such as ones an operator sets.
  `Retry-After` holds the whole seconds to wait ([What your client should allow
  for](rest-api.md#what-your-client-should-allow-for)).

## What your code should allow for

Additive changes arrive in minor releases, so code that keeps working across releases:

- ignores fields and JSON keys it does not know, and table properties and columns it does not know;
- accepts a value it does not know in a list of values that grows (statuses, kinds, event types,
  reasons and codes), for example by treating it as "other" ([Open lists](#open-lists));
- treats an error status it does not know by its class (`4xx`: the request, `5xx`: the server), and
  an exit code it does not know as a failure;
- receives a notification by its `event` and the fields it knows, treats an event it does not know as
  "other" and a field that is missing as "did not happen", and drops a message whose `delivery_id` it
  has seen;
- passes optional SDK arguments by keyword, and builds data classes by keyword;
- relies on the documented defaults for what it does not set.

## Open lists

**Every set of values in an answer is open, unless this page names it closed.** A minor release
may add a value to an open set, and that is additive: code that reads one keeps a value it does
not know instead of failing on it, for example by treating it as "other". This holds for every
status, outcome, state, kind, reason, code and event type, also for a field that is not listed
below and for one added later.

These are the open lists most likely to grow, as examples:

| List | Where you meet it |
|---|---|
| Run and task statuses | `status` of a run and of its tasks; a query's `status` |
| Why a run, task or job waits | `waiting_for.code` |
| Why a task failed | `failure.code` |
| Kinds of run and of task | `kind` of a run and of its tasks |
| Job states and trigger kinds | `state` of a job; `kind` of each of its `triggers` |
| What started a run | `trigger` of a run and of a waiting start; `last_run_trigger` and `waiting_trigger` of a job (`schedule`, `on_demand`, `deploy` today) |
| Column types | `type` of a column of a table and of a query's result; it is text, for example `long`, `decimal(10,2)` or `timestamptz` today. A later release may add types, for example for geometries |
| Table kinds and states | `kind` and `state` of a table (`state` is `published`, `not_published` or `kept` today) |
| Declared model kinds | `model_kind` of a table in a list, a search hit and a graph node; `kind` of a table's `model` (`fact`, `dimension`, `wide`, `staging`, `feature` today) |
| Search result kinds | `kind` of a search hit and of a kind's group in the counts |
| Graph node and edge kinds | `kind` of a node and of an edge of the catalog graph (`client.graph`) |
| Audit event types | `event_type` of an audit event |
| Notification event types and states | `event` and `state` of a job's notification; `event`, `status`, `trigger`, `signal`, `state` and `kind` of a `json` message |
| Connection kinds | `kind` of a connection |
| Model formats and input kinds | `format` of a model version; `kind` of each of its `inputs` |
| A/B test changes | `change` of each of a deploy's `ab_test_changes` and of each change of a test's history (`started`, `share_changed`, `ended`, `resumed` today) |
| A/B test states | `status` of a model's A/B test (`running`, `ended` today) |
| Health signals and their words | `signal` and `state` of a health signal; `state` of a health summary |
| Model drift | `kind` (`feature`, `prediction`), `state`, `measure` (`psi`, `null_rate`) and `observed.reason` of a model's drift result, and `state` of a version's and a model's `drift` summary; the notification event `drift` |
| Training profile states | `state` of a model version's training profile (`ready`, `due`, `failed`, `none` today) |
| Why a signal has no values | `observed.reason` of a health signal (`error`, `no_rows`, `not_finite`, `not_recorded`, `paused`, `reference_gone`, `retyped`, `too_few_rows` and `unreadable` today) |
| Outcome states | `<name>_state` of an [outcome set](python-assets.md#outcome-sets)'s rows (`known`, `open`, `missing` today) |
| Comparison kinds | `kind` of a model's comparison table (`metrics`, `groups` today; `client.models.comparisons`) |
| A/B comparison states | `state` of each row of [`lakana.compare_groups`](models.md#comparing-the-groups) (`ok`, `too_few` today) |
| Profile column kinds | `kind` of a column of a table's drift profile (`number`, `date`, `timestamp`, `category`, `other` today) |
| Needs your attention | `kind` of an item of the home page's attention list |
| Device sign-in | `state` of a poll of `lakana login --device`'s sign-in |
| Usage kinds | `kind` of an entry of the [usage records](usage.md) |
| Error codes | `code` of an error answer ([REST API](rest-api.md)) |

**Closed sets.** These never gain a value within a major version:

- the principal type: `USER` and `SERVICE_ACCOUNT`, wherever a value is sent (`type` of a
  principal, a session and `whoami`, `kind` of an owner, `principal_type` of a subject);
- a join step's `direction`: `many_to_one` and `one_to_many` (a finer cardinality goes into
  `fans_out` or a new field);
- an entry of a raw folder: `kind` `folder` or `file`.

The other values written in upper case keep that casing but are open: roles, privileges
(`Action`), audit event types, securable kinds and table kinds may each gain a value.

Lakana's own clients keep to it: the [Python SDK](sdk/index.md) keeps such a value as the server
sent it, a plain string; the command line prints it as sent, in table and JSON output, and passes
a value of an open list it does not know on to the server (`lakana search --kind` and
`--model-kind`, `lakana audit list --kind`, `lakana connection create --kind`); the web interface shows it by its code, beside a
neutral glyph, or as the fallback a list documents (a failure code it does not know reads as
`internal`, [Why did it fail](why-did-it-fail.md)). A value a client sends (a new kind of connection, say) is still checked by the
server, which refuses one it does not know in words.

## How Lakana keeps the promise

Every change is checked against the promise before it lands:

- **The REST API** has its OpenAPI document generated from the code; a breaking difference cannot
  land unless the change is marked breaking ([How Lakana keeps the
  promise](rest-api.md#how-lakana-keeps-the-promise)).
- **The Python SDK, the command line, the settings, the project files and the tools for AI agents**
  each have a list,
  generated from the code, of what this page promises about them: every documented name of the
  SDK with its parameters (their order, kind, whether required, default, type) and what it
  returns, and the fields of its data classes with their types; every command with its arguments
  and options (each spelling, whether required, default, allowed values, whether it is a flag or
  can be repeated) and the exit codes; every setting with its type, default, bounds, allowed
  values and old names; every key of the project files with the types, values and bounds it
  accepts; and every tool for AI agents with its parameters, the fields of its answer with their
  types, whether it only reads and what `--allow` it needs. Every change compares its lists with those of the branch it merges into, by the rules
  of this page, and a breaking difference in them cannot land unless the change is marked
  breaking.
- **A changed type in the SDK is shown for review.** A parameter's, a field's or a return
  value's type that changes (`str` to `str | None`, say) or is dropped is listed in the check's
  output as needing review, neither breaking nor additive: a wider parameter breaks no caller, a
  wider return value may, and the reviewer decides by the rules of this page.
- **What the lists do not hold is checked by review** until the freeze check before v1.0.0 adds it
  ([#977](https://github.com/lakana-labs/lakana/issues/977)): the type of a command option's value
  (text or a whole number, say), the shape of `--output json`, a setting's type beyond its name
  (any change to it is treated as breaking), what an asset reads from `ctx` (such as
  `ctx.watermark` and the fields of `ctx.run`), and a [log code](log-events.md) that is removed.
- **The stored formats, the fields of a notification and the exit codes** are pinned in Lakana's
  tests, so a change to one is a deliberate edit that says whether it breaks.
- **Every stored `lakana.*` name** comes from one list, from which its [reference
  page](stored-names.md) is generated. Lakana refuses to write a name that is not in it.
- **The deep links** are read from [their page](deep-links.md) by a test that opens each one in the
  web interface, and a second test holds the page to the same four addresses.

A breaking change marked as such still waits for the next major release from v1.0.0; before it,
the change is announced as described in [When it applies](#when-it-applies).
