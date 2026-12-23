# The REST API as a contract

Everything in Lakana goes through its REST API: the CLI, the SDK, the code a deploy runs and
the engines that read tables. This page says which parts of that API you can build on, what
Lakana promises about them, what counts as a breaking change, and how a removal is announced
before it happens.

## Two surfaces

| Surface | Routes | Versioned by | Its document |
|---|---|---|---|
| The platform API | everything under `/api/` (today `/api/v1/`) | Lakana, by the rules on this page | [`openapi.json`](openapi.json) |
| The Iceberg REST catalog | everything under `/v1/` | the Apache Iceberg REST catalog specification | the Iceberg project's |

### The platform API

Environments, tables, queries, deploys, runs, jobs, grants, secrets, artifacts and the rest of
what the CLI and the SDK do. It is Lakana's own, so Lakana carries its compatibility promise
(below).

### The Iceberg REST catalog

The routes that other engines and Iceberg clients use to find and commit tables. Lakana implements version 1 of the Iceberg REST catalog API (the `/v1/` routes of the
Apache Iceberg REST catalog OpenAPI specification): the configuration
(`GET /v1/config`), namespaces (create, list, load, update properties, drop) and tables (create,
list, load, commit, rename, drop). It does not send an `endpoints` list, so a client uses the
specification's default set of endpoints. The specification, not Lakana, decides what these
routes look like, so they are not in Lakana's `openapi.json` and the promise below does not
cover their shapes. What Lakana does change there is which commits it accepts (its checks of a
commit); such a change is announced in the changelog and the [upgrade
notes](../explanation/upgrades.md) like any other.

A commit's snapshot summary may not carry `lakana.task-run-id` or `lakana.task-claim`: Lakana
removes both from every snapshot a client commits, because only the platform records which Python
task attempt wrote a snapshot.

A table property whose name starts with `lakana.` (such as `lakana.history-key`, the key of a
history table) is Lakana's own: a client may neither create a table with one nor set or remove one
in a commit. Lakana refuses such a request with a 422 that names the property.

## The promise

The same promise covers Lakana's other public surfaces, the SDK, the command line, the project
files, the settings and the stored formats: [The stability promise](stability.md) says what it
means for each.

- **Before v1.0.0**, a minor release (0.N.0) may break the platform API, but only openly: the
  change is marked breaking, its `BREAKING CHANGE:` entry in the changelog says what changed and
  how to migrate, and the release's [upgrade notes](../explanation/upgrades.md) say what to do.
  A patch release (0.N.P) does not break it.
- **From v1.0.0**, a minor or a patch release never breaks the platform API. A breaking change
  waits for the next major release, and every route, field or parameter it removes is deprecated
  first (below).
- **An additive change can come in any release.** Build your client so that it keeps working
  when the API grows (below).

## What counts as breaking

A change is breaking when a call that worked, or a reading of an answer that worked, may stop
working:

- a route, or one method of a route, is removed;
- a parameter, a request field, a request body, a response field, a documented response or a
  media type is removed;
- a new parameter, request field or request body is required, or an optional one becomes
  required;
- a request value accepts less than before: a narrower type, a new or tighter limit (length,
  size, number of items) or pattern, a new list of allowed values, a changed default, or other
  fields refused;
- a response value may now be missing, `null`, or of another type;
- an allowed value of a field or a parameter is removed;
- the status code of a documented response changes (the old code is a removed response).

## What counts as additive

Everything else that changes the platform API:

- a new route, method, optional parameter or optional request field;
- a new response field, a new documented response, a new media type;
- a new allowed value of a field or a parameter;
- a request value that accepts more than before;
- a deprecation.

A change of wording (summaries, descriptions, titles) is neither: it is not part of the contract.

## What your client should allow for

The additive changes above arrive in minor releases, so a client that keeps working across
releases:

- ignores response fields it does not know;
- accepts a value of a field it does not know (an allowed value added since it was written), for
  example by treating it as "other": statuses, kinds, event types, reasons and codes are [open
  lists](stability.md#open-lists) that grow in minor releases;
- treats an error status it does not know by its class (`4xx`: the request, `5xx`: the server);
- expects `429 Too Many Requests` from any route, and then waits the whole seconds of its
  `Retry-After` header before it asks again: every route documents it. Today only the sign-in
  routes answer it, for limits built into Lakana (some of them settings); a later release may add
  limits to other routes, such as ones an operator sets;
- sends only the parameters and fields it needs, and relies on the documented defaults for the
  rest.
- may name its version in the `X-Lakana-Client-Version` header, as the SDK and the command line
  do: a server whose `major.minor` is older then answers 400 `client_newer_than_server`, in
  words, instead of failing later on a route or field it does not have. A client that sends no
  header is never refused ([Versions that work
  together](stability.md#versions-that-work-together)).

## Deprecations

From v1.0.0, a route, a field or a parameter that is to be removed is deprecated first:

- **It keeps working** for at least two minor releases and at least three months, whichever is
  longer, and it is removed only in a major release.
- **It is marked** with `deprecated: true` in the OpenAPI document, on the route, the field or the
  parameter, and on its page in this documentation.
- **A deprecated route says so in its answers**, a refusal included (an internal server error
  is the exception): the `Deprecation` header
  (RFC 9745) carries the day it was deprecated, as `@` and the Unix time (for example
  `Deprecation: @1803859200` for 1 March 2027), and when the day of its removal is known, the
  `Sunset` header (RFC 8594) carries it as an HTTP date (`Sunset: Wed, 01 Sep 2027 00:00:00
  GMT`). The OpenAPI document has the same days as `x-deprecated-since` and `x-sunset`.
- **It is announced** in the changelog of the release that deprecates it and in its upgrade notes,
  with what to use instead.

Nothing is deprecated today.

## Where to get the document

The OpenAPI 3.1 document of the platform API is in three places:

- **On this site:** [`openapi.json`](openapi.json), for the documented release.
- **On each release:** the file `lakana-openapi.json` on the release's page on
  [GitHub](https://github.com/lakana-labs/lakana/releases), with the release's version in
  `info.version`.
- **On your instance:** the server answers `GET /openapi.json`, without signing in, and shows the
  same document as pages at `/docs`. That document also lists the Iceberg REST catalog's routes,
  and has no version of its own.

Every route in the document has a short summary and a description written for the people who
call it: who may call it, what it does and the main refusals with their status codes. The error
answers (`401`, `403`, `404`, `409` and others) are listed with the routes that return them, and
`429` with every route, each
with the body `{"detail": "...", "type": "...", "code": "..."}`. A change of that wording is not a
change of the contract. `code` is the error's stable name in lower snake case, such as `not_found`
or `model_commit_task_only`: every error answer has one, from the default of its kind
(`not_found`, `permission_denied`, `conflict`, `invalid`, ...) or a more precise one where a
route documents it. A request that does not fit its route (a 422 whose `detail` is a list of
problems) has `invalid_request`; a path the API does not have answers 404 `not_found`, and a
method the path does not take 405 `method_not_allowed` (both without `type`); a failure the
server did not expect answers 500 `internal_error` with a message that names no detail of it
(the server's log has them). A code is never renamed; new codes may appear, so a client
treats one it does not know by the status. Tell refusals apart by `code`, not by `type`: `type`
names a class of the server's code and will be removed before v1.0.0. Every route is described below, in [The routes, by area](#the-routes-by-area).

## The routes, by area

These pages are generated from the OpenAPI document, one page per area of the API, and list each
route with its parameters, its request body and its answers.

<!-- generated:begin rest-pages -->
- [Environments](rest/environments.md): 14 routes
- [Namespaces](rest/namespaces.md): 6 routes
- [Queries](rest/queries.md): 7 routes
- [Saved queries](rest/saved-queries.md): 6 routes
- [Tables](rest/tables.md): 33 routes
- [Search](rest/search.md): 2 routes
- [Catalog](rest/catalog.md): 3 routes
- [Glossary](rest/glossary.md): 2 routes
- [Graph](rest/graph.md): 4 routes
- [Artifacts](rest/artifacts.md): 12 routes
- [Models](rest/models.md): 15 routes
- [Principals](rest/principals.md): 16 routes
- [Groups](rest/groups.md): 6 routes
- [Tokens](rest/tokens.md): 4 routes
- [Task tokens](rest/task-tokens.md): 3 routes
- [Grants](rest/grants.md): 3 routes
- [Row filters](rest/row-filters.md): 3 routes
- [Column masks](rest/column-masks.md): 3 routes
- [Secrets](rest/secrets.md): 5 routes
- [Connections](rest/connections.md): 11 routes
- [Repositories](rest/repositories.md): 8 routes
- [Package indexes](rest/package-indexes.md): 5 routes
- [Deploys](rest/deploys.md): 12 routes
- [Runs](rest/runs.md): 14 routes
- [Jobs](rest/jobs.md): 7 routes
- [Audit](rest/audit.md): 1 route
- [CI trust rules](rest/ci-trust-rules.md): 8 routes
- [Access](rest/access.md): 5 routes
- [Auth](rest/auth.md): 4 routes
- [Whoami](rest/whoami.md): 2 routes
- [Sign in](rest/sign-in.md): 29 routes
- [Settings](rest/settings.md): 3 routes
- [Info](rest/info.md): 1 route
- [Status](rest/status.md): 1 route
- [Interface](rest/interface.md): 4 routes
- [Home](rest/home.md): 3 routes
<!-- generated:end rest-pages -->

## How Lakana keeps the promise

The document is generated from the code and committed with it. Every pull request compares its
copy with the one on the branch it merges into: a breaking difference needs the change to be
marked breaking, so it cannot land by accident, and an additive one only updates the file.
