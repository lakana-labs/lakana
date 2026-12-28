# Runs, queries and deploys lists

The three lists that show what happened in an environment: the filters of each, the order, the
cursor that pages through it, who sees what, the commands, the SDK and the routes. For the steps,
see [Find a run, a query or a deploy](../how-to/find-a-run.md). The dropped tables of an
environment, its expiring tables and its namespaces are paged the same way; they are described
under [Other paged lists](#other-paged-lists).

## The lists

| List | Command | Needs | Order |
|---|---|---|---|
| Runs | `lakana runs list` | `READ_ENVIRONMENT` | creation time, newest first; equal times by id |
| Queries | `lakana query list` | `SUBMIT_QUERY`; `MANAGE_ENVIRONMENT` shows everyone's | running, then queued, then (with `--ended`, or an ended status) ended ones |
| Queries of every environment | `lakana query list --all-environments` | none: an environment where you hold neither `SUBMIT_QUERY` nor `MANAGE_ENVIRONMENT` is left out | as the queries of one environment, over all of them |
| Runs of every environment | `lakana runs list --all-environments` | none: an environment where you lack `READ_ENVIRONMENT` is left out | as the runs of one environment, over all of them |
| Deploys | `lakana deploys list` | `READ_ENVIRONMENT` | creation time, newest first; equal times by id |
| Deploys of every environment | `lakana deploys list --all-environments` | none: an environment where you lack `READ_ENVIRONMENT` is left out | as the deploys of one environment, over all of them |

Every filter narrows the list; filters combine with AND. A filter is never a way to see more than
the list shows without it.

## Other paged lists

| List | Command | Needs | Order |
|---|---|---|---|
| Dropped tables of an environment | `lakana table list --dropped` | `READ_ENVIRONMENT`; a table you may not read is left out | drop time, newest first; equal times by table id |
| Expiring tables | `lakana table expiring [--namespace NAMESPACE]` | `READ_ENVIRONMENT`; a table you may not read is left out | expiry time, soonest first; equal times by name, then id |
| Namespaces | `lakana ns list [--parent PATH] [--depth 1]` | `READ_NAMESPACE` on the environment; a namespace you may not read is left out | the namespace's path parts, so `a`, `a.b`, then `ab` |
| Orphans | `lakana orphans` | `READ_ENVIRONMENT`; an orphan you may not read is only counted as hidden | repository, then table name |
| Artifacts | `lakana artifact list [--namespace NS]` | `READ_ENVIRONMENT`; an artifact you may not read is left out | namespace parts, then name |

Each row of the dropped tables, the orphans and the artifacts has `actions`: what your rights
allow on it. A dropped table has `["undrop"]` when you hold `DROP_TABLE` on its namespace and
`CREATE_TABLE` on its name. An orphan has `["drop"]` when you hold `DROP_TABLE` on it; a dropped
orphan (`exists: false`) has none, so restore it from the dropped tables. An artifact has
`["drop"]` on the same right. A client offers only these actions. The server still checks every
request. See [What you may do with a table](table-list.md#what-you-may-do-with-a-table).

`--namespace` keeps that namespace and the ones beneath it. `--parent` keeps every namespace below
the parent at every depth, and `--depth 1` keeps only its direct children (the top level without a
parent). They take `--limit` and `--cursor` like the lists above.

One request reads only the first page of these lists. Follow `next_cursor`, or use
`client.tables.iter_dropped(env)`, `client.tables.iter_expiring(env)`, `client.namespaces.iter(env)`,
`client.orphans.iter(env)` and `client.artifacts.iter(env)`, which walk every page.

## Filters

| Filter | Option and parameter | Values | Lists |
|---|---|---|---|
| Repository | `--repo`, `repository` | a repository name; an unknown name is `404` | runs, deploys |
| Status | `--status`, `status` | runs: `queued`, `running`, `succeeded`, `failed`, `cancelled`. Queries: the same words in any letter case (the list shows them in capitals). Repeat the option or separate the values with commas: `failed,cancelled` | runs, queries |
| Trigger | `--trigger`, `trigger` | `schedule`, `on_demand`, `deploy`; repeat or separate with commas. A run started with `lakana run` has none and matches no trigger | runs |
| Job | `--job`, `job` | the name of a job | runs |
| Since | `--since`, `since` | an ISO 8601 time with a time zone, for example `2026-10-18T09:30:00Z`. Runs: the run was created at or after it. Queries: the ended queries listed are those that ended at or after it, of any age | runs, queries |
| Submitter | `--submitter`, `submitter` | a principal's name; none of that name's queries is shown to someone who may not see them | queries |
| Origin | `--origin`, `origin` | where the query came from: `written` (SQL someone wrote), `preview` (a table's preview), `check` (the rows or the count of a check), `write` (SQL that writes a table), `maintenance` (a table's maintenance) or `task` (a read or write of a pipeline task). Repeat the option or separate the values with commas | queries |

`--since` on the command line also takes a date (`2026-10-18`) or a time without a time zone, which
is read in the time zone of your computer. The route needs the time zone: `since=2026-10-18T09:30:00`
is refused with `422`.

A query status that has ended (`succeeded`, `failed`, `cancelled`) lists the queries that ended in
the last 24 hours, with or without `--ended`. With `--since`, it lists those that ended at or after that
time instead, however long ago: `--ended --since 2026-10-01` lists every query that ended since
the first of October. `--since` changes only the ended queries; the running and queued ones are
always listed.

`--all-environments` lists the queries of every environment you may query at once, in the order of
the list of one environment, and adds an `environment` column after the id. In each environment you
see what its own list shows you: everyone's queries where you hold `MANAGE_ENVIRONMENT`, your own
elsewhere. An environment where you may not query is left out; the list is never refused for it.
It does not take `--env`.

## Paging

Every list of the platform API answers the same way, the short ones too, such as the environments or
the members of a group:

```json
{"items": [], "next_cursor": null}
```

`limit` (`--limit`) is the most rows per page: 1 to 1,000, 100 by default. When more rows follow,
`next_cursor` holds a text: send it as `cursor` with the same filters for the next page. It is
`null` on the last page. A row you may not read is left out before the page is cut, so it never makes a
page short. The command prints the line that shows the next page:

<!-- output -->
```text
More results: lakana runs list --env dev --status failed --limit 50 --cursor eyJrIjogInJ1bnMiLCAibyI6ICIyMDI2LTEwLTE4VDA5OjMwOjEyLjM0NTAwMCswMDowMCIsICJpIjogIjVjMGI3ZDRlLTJmMWEtNGI4ZS05ZDYzLTBhMWU3YzRmOWIyMSJ9
```

With `--output json` the command prints one object, `{"items": [...], "next_cursor": ...}`, and the
line goes to stderr. The cursor is
opaque: pass it back unchanged, with the same filters and the same order. `limit` may change from one
page to the next. Every page checks your rights again, so a cursor opens nothing.

A page continues strictly after the last row of the previous one. A run, query or deploy that
arrives while you page is never shown twice, and none that was there is skipped. The one exception
is a query that changes from queued to running between two pages, which moves to another part of
the order of queries.

A cursor belongs to its list, its filters, its order and the person who got it. The search, the
glossary's terms and the lists of tables read texts in your language, so their cursor also belongs
to the language: a program that pages sends the same `lang`, or the same `Accept-Language` header,
with every page. With any other question a cursor is
refused with `422` and the code `cursor_mismatch`; one that was cut short or changed has the code
`cursor_invalid`. The runs of an A/B test also answer `cursor_invalid` when the entry the last page
ended with has left the list since. Start again without `cursor`. An upgrade may end the cursors that were given out
before it, so do not store one.

These answers are not lists and do not page this way: the
[graph](graph.md) routes, whose pages hold nodes and the edges between them, and
`GET /api/v1/environments/{env}/orphaned-locations`, which reports what one look at the storage found.

## Sorting

Every list that can grow long sorts by a column on the server, so the order holds across every
page: `sort` and `order` on the route, and for the lists with a command also `--sort FIELD` and
`--order asc|desc` on the command line and `sort` and `order` in the SDK. Without them a list
keeps its own order, and without `order` a field runs in its own direction. In the web interface
the same order is chosen by pressing a column's header, and it stays in the address, so a shared
link opens sorted the same way. A screen that shows two lists keeps each one's sort under its own
name (`grantsSort`, `membersSort`, …).

| List | Command | Fields (default first) | Without `--order` |
|---|---|---|---|
| Runs, of one environment or every one | `lakana runs list` | `created`, `name` (the job's, else the repository's), `status`, `environment`, `trigger` (what started it; a run started with `lakana run` has none and comes last), `duration` (from its start to its end; while it runs, to the moment the first page was read, the same on every page; one not started last), `tasks` (how many) | `created`, `duration` and `tasks` from the largest; the others from A; runs of one value newest first |
| Deploys, of one environment or every one | `lakana deploys list` | `created`, `status`, `kind`, `repository`, `who` (whoever asked for it; a deploy whose submitter was deleted last) | `created` newest first; the others from A, deploys of one value newest first |
| Jobs | `lakana job list` | `name`, `status` (the last run's), `last_run`, `next_run`, `repository`, `environment`; by repository, then name, without `--sort` | `last_run` latest first; the others from A or soonest first; a job without a value (never run, no next run) last |
| Connections, of one environment or every one | `lakana connection list` | `created`, `name`, `status` (the last test: failed first, then queued or running, then passed, never tested last), `kind`, `environment` | `created` newest first; the others ascending, one state, kind or environment by name |
| Saved queries, of one environment or every one | `lakana query saved list` | `name`, `updated`, `created` | `name` from A; the times latest first |
| Principals (Access › People) | `lakana principal list` | `created`, `name`, `status` (active first, then by name) | `created` newest first; the others ascending |
| Audit log | `lakana audit list` (only `--order`) | `occurred`, `event` (the type), `who` (an event of no principal last), `on` (the environment, namespace and table; an event on the whole instance first) | newest first; `asc` is oldest first; the others from A, events of one value newest first |
| Queries, of one environment or every one | route only | `created` (when submitted), `status`, one order for every state; without `sort`, running, then queued, then ended | `created` newest first; `status` from A, one state newest first |
| Grants (Access › Grants, a group's grants, a table's Access tab) | route only | `granted`, `who` (the person's or group's name), `what` (the role or action), `on` (the environment, namespace and table; a grant on the whole instance first) | `granted` newest first; the others from A, grants of one value newest first |
| Groups | route only | `created`, `name` | `created` newest first; `name` from A |
| Row filters and column masks | route only | `created`, `who`, `on`, and for column masks `column` | `created` newest first; the others from A, policies of one value newest first |
| Every owner's live tokens (Access › Tokens) | route only | `created`, `owner`, `name`, `last_used`, `expires` (a token with no recorded use, or that never ends, last) | `created` and `last_used` latest first; the others from A or soonest first |
| Live task tokens | route only | `issued`, `environment`, `purpose` (the job of its run, else its asset; one minted by hand last), `acts_as` (the principal it signs in as), `expires` | `issued` newest first; the others from A or soonest first |
| Dropped tables, of an environment or a namespace | route only | `dropped`, `name` (the table's, then its namespace), `purge` (when its files are deleted) | `dropped` latest first; the others from A or soonest first |
| Expiring tables | route only | `expires` (then the dotted name), `name` | ascending |
| Orphans | route only | `repository` (then the table), `name` (the table's), `kind` (one of no known kind last) | ascending |

The web interface sorts the short lists it holds whole in the browser instead: a group's members,
an artifact's open uploads (at most 16), and the lists of Settings and of a table's pages. A
column whose values have no order that means something does not sort: a commit's hash, an
upload's id, free-text notes, reasons and descriptions, the expression of a row filter or a
column mask, the details of an audit event, the why of an expiring table, a connection's address
and how many projects use it, a health signal's observed value and band, and a job's schedule
(cron text has no order that means something). Home's panels and the Jobs page's Running now and
Failed sections keep their own order: they are the newest few.
The raw file browser of a place lists what the object store answers, a folder at a time, in the
store's own order, and does not sort.

Names sort by code point after lower-casing, so `alpha`, `Beta`, `gamma` come in that order. Only
the letters A to Z are lower-cased the same everywhere: SQLite lower-cases ASCII letters only,
PostgreSQL every letter its database's locale knows, and the jobs list folds names in Python
(`ß` as `ss`), so a name with other letters can sort elsewhere on another database. Saved queries
sort by their folded name (`casefold`), stored with them, the same everywhere. Equal values sort
by the row's id, so a row whose sort value does not change while you page is never repeated or
skipped. A row whose value changes between two pages (a run that starts while the list is sorted
by state, a saved query edited while it is sorted by Changed) can move from one page to another:
it may come again on a later page, or not at all. The web interface shows a row that comes again
once. A sort shows exactly the rows the list shows without it: it never adds a row you may not
see, and the audit log records a read the same way in every order. Send the same `sort` and `order` with every page: the cursor names its
order, and a cursor of another order, or of the list's own order, is refused with `422` and a
message that names both, instead of being read in the wrong order. Another field, or another
direction, is `422` with the fields the list takes.

## Refusals

| Cause | Answer |
|---|---|
| a status, trigger, origin, `sort`, `order` or `limit` that is not allowed | `422`; the message names the parameter and the allowed values |
| `since` without a time zone, or not a time | `422`; the message shows how to write it |
| a cursor that was cut short, changed or never issued | `422`, `cursor_invalid` |
| a cursor of another list, other filters, another order or another person | `422`, `cursor_mismatch` |
| an unknown repository | `404` |
| a caller who may not read the environment | `403` |
| a manager's list that shows other people's queries, or a page of the audit log that shows other people's events, and could not be recorded in the audit log (see [Audit](#audit)) | `503` with `Retry-After`; nothing is listed, and the message names the cause |

## Audit

A list of runs or deploys is not audited, and neither is a list of your own queries. When a manager's
query list shows someone else's query, or filters on someone else with `--submitter`, the audit log gets
one `ACTIVITY_VIEWED` event (a page of `--all-environments` one for each environment you manage
where the page shows someone else's query or `--submitter` names someone else), and so does seeing
the readers of a table
([table health](table-health.md#audit)), reading the audit log itself (`lakana audit list`) when
the page shows someone else's events or filters on someone else with `--principal-id` (or the route's
`principal_name`, as Settings › Audit log sends it) or on someone else's token with `--token-key-id`, and an
administrator's read of someone else's private saved query (`lakana query saved list` or `show`;
[Save and share a query](../how-to/save-and-share-a-query.md)), one event per environment shown:

| Field | Value |
|---|---|
| principal | who looked |
| `token_key_id` | the key id of the personal access token they looked with, or `null` ([which token acted](../how-to/export-and-keep-the-audit-log.md#which-token-acted)) |
| object | the environment of the query list or of the saved queries, the table whose readers were shown, or the instance for the audit log |
| `detail.view` | `queries`, `table_readers`, `audit_log` or `saved_queries` |
| `detail.filters` | the filters of the first look: `include_ended` (true when `since` listed the ended runs), `status`, `origin`, `since` (UTC, only when given) and `limit` for queries, `days` for readers, `event_type`, `environment`, `token_key_id` (only when given), `since`, `until` and `limit` for the audit log, `limit` for a list of saved queries (none for one saved query) |
| `detail.rows_shown` | how many rows the answer showed |
| `detail.others_shown` | how many of them were other people's (a deleted principal's, and an event of nobody, such as a failed sign-in, included); for saved queries, other people's private ones |
| `detail.distinct_others` | how many other people those rows belong to |
| `detail.targeting_key` | `{"submitter": "NAME"}` when the query list was filtered on someone else, `{"principal_id": "ID"}` when the audit log was, also by that person's token, else `null` |

The event never holds the names of the people seen, the ids of their queries or any SQL. The same
person, token, view, environment or table and targeting key write one event per window: the next page,
another status or event type, `--ended` and a screen that refreshes itself add nothing. Looking only at
your own queries or your own events, filtering on yourself, and a task's token record nothing. An
instance administrator is recorded like anyone else.

If the event cannot be written, for example because the database is full, the list is refused with
`503` and shows nothing; try again in a moment, and if it keeps failing ask the operator to check the
server's database. Read the events with:

<!-- source: docs/examples/getting-started/run.sh#view-audit -->
```bash
lakana audit list --event-type ACTIVITY_VIEWED
```

| Setting | Default | Meaning |
|---|---|---|
| `LAKANA_AUDIT__VIEWS_ENABLED` | `true` | Record the event; `false` turns it off. |
| `LAKANA_AUDIT__VIEW_WINDOW_MINUTES` | `60` | Minutes during which the same view by the same person with the same token writes no second event (1 to 1,440). |

### Other people's query text and column values in the audit log

Two fields of an event can hold content, which may be anything a table holds:

| Event | Field | What it holds |
|---|---|---|
| `QUERY_COMPLETED` | `detail.sql_text` | the SQL text of the query |
| `TABLE_WRITE` | `detail.watermark` | the highest value of an incremental write's key column, a value from the table, such as `date:2026-10-20` or `long:7340219` |

Reading the audit log needs `READ_AUDIT_LOG`; seeing these fields in **someone else's** events
needs `READ_QUERY_TEXT` as well, which no role carries, `ADMIN` included. `READ_QUERY_TEXT` covers
query text and column values in audit events, nothing else. Without it:

- **Query text** shows its SHA-256 and its length in characters, so that the same query can still
  be recognised across events. The hash is not a secret: someone who guesses the exact text can
  confirm the guess, which is easy for a short or common query.
- **A watermark** shows only `{"hidden": true}`: no hash and no length. Its values are numbers,
  dates and times, few enough to try them all against a hash, so a hash would give the value away.

<!-- output -->
```text
"sql_text": {"sha256": "9f1c...e2", "length": 57}
"watermark": {"hidden": true}
```

Your own events always show in full. Holding `READ_TABLE` on the table does not show a watermark
either: the right is about the audit log. A field of an event that the server does not know how to
classify shows `{"hidden": true}` too. An administrator gives the right to a person with
`lakana grant create --kind INSTANCE --principal NAME --action READ_QUERY_TEXT`; the grant and its
revoke are in the audit log like every grant, and `lakana access explain NAME` lists it. It is given
on the instance only.

How much text a new event stores is set on the server and every worker:

| Setting | Default | Meaning |
|---|---|---|
| `LAKANA_AUDIT__QUERY_TEXT` | `full` | `full` stores the text; `hash` only its SHA-256 and length, so the text itself is not kept; `off` neither (`null`). Events already written keep what they stored. A query's own record keeps its text for its submitter either way. |

## SDK and REST

| What | SDK | Route |
|---|---|---|
| One page of runs | `client.runs.list(env, ...)` | `GET /api/v1/environments/{env}/runs?repository=&status=&trigger=&job=&since=&limit=&cursor=` |
| Every run that matches | `client.runs.iter(env, ...)` | the same route, page by page |
| Queries | `client.queries.list(env, ...)`; `client.queries.iter(env, ...)` | `GET /api/v1/environments/{env}/queries?include_ended=&status=&submitter=&origin=&since=&limit=&cursor=` |
| Queries of every environment | `client.queries.list(...)`; `client.queries.iter(...)`, without an environment | `GET /api/v1/queries?environment=&include_ended=&status=&submitter=&origin=&since=&limit=&cursor=`; answers `{"items": [...], "next_cursor": ...}` |
| Environments where you may query | `client.queries.environments()` | `GET /api/v1/queries/environments`; answers `{"items": [{"name": ..., "protected": ...}], "next_cursor": ...}`, by name |
| Deploys | `client.deploys.list(env, ...)`; `client.deploys.iter(env, ...)` | `GET /api/v1/environments/{env}/deploys?repository=&limit=&cursor=` |
| Dropped tables of an environment | `client.tables.list_dropped(env, ...)`; `client.tables.iter_dropped(env)` | `GET /api/v1/environments/{env}/dropped-tables?limit=&cursor=`; answers `{"items": [...], "next_cursor": ...}` |
| Expiring tables | `client.tables.expiring(env, ...)`; `client.tables.iter_expiring(env, ...)` | `GET /api/v1/environments/{env}/expiring-tables?within_days=&namespace=&limit=&cursor=` |
| Namespaces | `client.namespaces.list(env, ...)`; `client.namespaces.iter(env, ...)` | `GET /api/v1/environments/{env}/namespaces?parent=&depth=&limit=&cursor=` |

The routes answer `{"items": [...], "next_cursor": ...}` ([Paging](#paging)). Every list of the SDK
works in one way:

- **`list(..., limit=None, cursor=None)`** returns one `Page`: `items`, and `next_cursor`, which is
  `None` on the last page. A page can be looped over and has a length, both of its own items only.
  Without `limit` it holds up to 100. `lakana.types.Page` is its class.
- **`iter(..., page_size=100)`** yields every item and asks for the next page when it needs one.
  Use it when you want all of them.
- **Another list of the same resource** has its noun in both names: `client.groups.list_members(name)`
  and `client.groups.iter_members(name)`.
- **Every environment:** where the environment may be left out (connections, deploys, queries, runs
  and saved queries), the list is of every environment you may read. An empty text is refused, so
  a variable that is not set never lists everything by accident.

The SDK takes a status or trigger as one word or a list of words, and `since` as a `datetime`
with a time zone.

```python
from datetime import UTC, datetime

import lakana

client = lakana.Client()
page = client.runs.list(
    "dev", status=["failed", "cancelled"], since=datetime(2026, 10, 18, tzinfo=UTC), limit=50
)
for run in page:
    print(run.id, run.status, run.job)
if page.next_cursor is not None:
    more = client.runs.list(
        "dev",
        status=["failed", "cancelled"],
        since=datetime(2026, 10, 18, tzinfo=UTC),
        limit=50,
        cursor=page.next_cursor,
    )
```
