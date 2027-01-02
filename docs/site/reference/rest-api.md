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
(below). Its routes start with `/api/v1`, and they keep that address for the whole of Lakana 1.x:
a new version of the platform API would come with a new major release of Lakana.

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

A commit's snapshot summary may not carry a `lakana.*` entry: Lakana removes every one from the
snapshots a client commits, because only the platform records what wrote a snapshot ([Stored
names](stored-names.md)).

A client may store column statistics in a Puffin file and commit them with `set-statistics`, and
remove them with `remove-statistics`. Lakana keeps the entry in the table's metadata and does not
use it in its own queries.

A table property whose name starts with `lakana.` (such as `lakana.history-key`, the key of a
history table) is Lakana's own: a client may neither create a table with one nor set or remove one
in a commit. Lakana refuses such a request with a 422 that names the property.

### Table properties that Lakana's writes follow

Lakana's own writes follow these table properties. Numbers outside the limits are treated as the nearest limit, and 0 and
negative numbers as the default. A value that is not a whole number is refused when something is written.

| Property | Default | Limits |
| --- | --- | --- |
| `write.target-file-size-bytes`, for query results, uploads that create or replace a table, and [merging small files](../how-to/merge-small-files.md) | 128 MiB | 4 MiB to 128 MiB |
| `write.target-file-size-bytes`, for appended files, merges and history tables | 512 MiB | 4 MiB to 512 MiB |
| `write.parquet.row-group-limit` | 1,048,576 rows | 10,000 to 1,048,576 rows |
| `write.parquet.page-row-limit` | 20,000 rows | 1,000 to 1,048,576 rows |
| `write.parquet.page-size-bytes` | 1 MiB | 64 KiB to 16 MiB |
| `write.parquet.dict-size-bytes` | 2 MiB | 64 KiB to 16 MiB |
| `write.parquet.compression-level` | the codec's own | what the codec allows, at most 12 for zstd and 9 for others |
| `commit.manifest.target-size-bytes` | 8 MiB | 64 KiB to 32 MiB |
| `commit.manifest.min-count-to-merge` | 100 | 2 to 10,000 |
| `write.summary.partition-limit` | 0 (off) | 1 to 100 |

For a compression level, 0 and negative numbers mean what they mean to the codec; a codec without levels ignores it. The size
of a data file counts the rows as they are in memory; on disk a file is usually smaller. A file ends with the batch of rows
that reaches the size, so it can hold somewhat more. The properties of the table stay as they are, and other programs that write to
it follow them in their own way.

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
  `Retry-After` header before it asks again: every route documents it, and nothing was done. It is
  a limit of yours, your token's or your address's: the sign-in routes, one result page or file at
  a time, open table uploads, repository checks. A later release may add limits to other routes. A
  server that is full for everyone answers `503`, also with `Retry-After`. With the code
  `server_busy` the request was not started, so any request, a write too, may be sent again. This
  holds as long as no proxy or load balancer in front [repeats writes by
  itself](../how-to/run-several-servers.md#what-the-load-balancer-must-do);
- sends only the parameters and fields it needs, and relies on the documented defaults for the
  rest.
- may name its version in the `X-Lakana-Client-Version` header, as the SDK and the command line
  do: a server whose `major.minor` is older then answers 400 `client_newer_than_server`, in
  words, instead of failing later on a route or field it does not have, and a server that no longer
  answers a client that old answers 400 `client_older_than_server`. A client that sends no
  header is never refused ([Versions that work
  together](stability.md#versions-that-work-together)).

## Lists

Every list answers `{"items": [...], "next_cursor": ...}` and takes `limit` (1 to 1,000, 100 by
default) and `cursor`. Send `next_cursor` back as `cursor`, with the same filters, until it is
`null`. An array inside one object, such as the columns of a table, is not a list and is always
whole. [Paging](lists.md#paging) has the rules.

## Snapshot ids

The id of a table's snapshot is text in every answer and in every request
(`"snapshot_id": "4589123456789012345"`), in the maps of tables to snapshots (`snapshots`), in a
maintenance report and in an audit event's details as well. It is a 64-bit number, and a program
that reads it as a JSON number may round it: keep it as text, and send it back as you got it. On an
edge of a lineage graph, where the source or the target is an artifact, the same field holds the
artifact's version, as text too. The Iceberg REST catalog keeps the numbers that its
specification has.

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

**An old spelling of a value** that a request may still send is not in the OpenAPI document, which
lists the values that stay. The route's text names it, and every answer to a request that used it
carries the `Deprecation` header, a refusal (4xx) included, unless the request was refused before
its values were read (a missing sign-in, or a body that does not fit the route). One is accepted
today: the connection kind `sqlite-file`, now
`sqlite_file`, until 1.0.0.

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
with the body of [an error](#error-codes). A change of that wording is not a change of the
contract. Every route is described below, in [The routes, by area](#the-routes-by-area).

## What a delete answers

A `DELETE` answers `204` without a body. One answers `200` with a body:
`DELETE /api/v1/environments/{env}/namespaces/{path}/artifacts/{name}/versions/{version}` lists the
files it freed and the ones it kept, which cannot be read afterwards.

## Error codes

Every refusal and failure of the platform API has one body:

```json
{"detail": "The request is not valid: limit: Input should be less than or equal to 1000.",
 "code": "invalid_request",
 "problems": [{"field": "limit", "message": "Input should be less than or equal to 1000"}]}
```

- `detail` is one text for a person: what went wrong and, where there is one, the next step.
- `code` is the error's stable name. Tell refusals apart by it, never by `detail`. New codes may
  appear, so treat one you do not know by the status.
- `field` names the field of the request body the error concerns, where the server knows it.
- `reason` and `state` say why, with the codes whose line below names them.
- `problems` lists everything wrong with a request that does not fit its route, each with its
  `field` and `message`, only with `invalid_request`.

A `401`, `403` or `404` never says more than you may know: `not_found` also stands for something
you may not see. The [Iceberg REST catalog](#the-iceberg-rest-catalog) answers in the shape of
its own specification, `{"error": {"message", "type", "code"}}`, where `code` is the HTTP status.

| Code | Status | When |
|---|---|---|
| `ab_test_not_found` | 404 | The model has no A/B test of this name in the environment. |
| `admin_binding_needs_admin` | 403 | Runs write, or would write, as an administrator's service account, so only an administrator binds it or changes the repository's URL, default ref or known hosts. |
| `admin_deactivation_needs_admin` | 403 | Only an administrator deactivates an administrator. |
| `already_exists` | 409 | Something of this name exists already. |
| `append_concurrency_limit` | 429, 503 | Too many uploads run at once: another of yours (429), or the limit of the server or of your account (503); the text says which. |
| `append_read_timeout` | 408 | The request body did not arrive in time; nothing was written. |
| `audit_unavailable` | 503 | The read has to be recorded in the audit log, and that failed, so nothing is shown. |
| `bad_request` | 400 | The request could not be read. |
| `check_not_in_run` | 404 | The run has no result for this check. |
| `check_result_gone` | 500 | The check result no longer exists, or is not one of this table. |
| `check_sql_gone` | 409 | The check's SQL can no longer be read from the project version its run used. |
| `checked_snapshot_gone` | 500 | The snapshot the check read was removed by maintenance. |
| `cli_grant_refused` | 400 | The code of a command-line sign-in is wrong, used or expired; start `lakana login` again. |
| `client_disconnected` | 400 | The client closed the connection before the body arrived in full. |
| `client_newer_than_server` | 400 | The client's `major.minor` is newer than the server's. |
| `client_older_than_server` | 400 | The client is older than the oldest `lakana` the server answers (0.26). |
| `conflict` | 409 | The request conflicts with the current state; the message says what to change. |
| `csrf_refused` | 401 | A browser request without its session's CSRF token. |
| `cursor_invalid` | 422 | The `cursor` is not one this server issued: cut short, changed or from before an upgrade; or, for the runs of an A/B test, the entry it points at has left the list. Start again without it. |
| `cursor_mismatch` | 422 | The `cursor` belongs to another list, other filters, another sort, another language or another person; start again without it. |
| `download_concurrency_limit` | 503 | The server sends as many artifact files as it allows at once, to everybody or to your account; the text says which. |
| `drift_days_out_of_range` | 422 | `days` is outside what the drift history keeps. |
| `graph_busy` | 503 | The metadata graph question took too long; ask again later, or a narrower one. |
| `host_not_allowed` | 421 | The `Host` header is not the instance's public address. |
| `http_error` | 4xx | Another refusal of the HTTP layer, by its status. |
| `internal_error` | 5xx | The server failed unexpectedly; the cause is in its log. |
| `invalid` | 422 | A value is not allowed; the message says which and why, and `field` names it where known. |
| `invalid_request` | 422 | The request does not fit the route's parameters or body; `problems` lists each problem. |
| `is_a_model` | 409 | The name is a model's, so no plain artifact version may be stored under it. |
| `kept_after_check` | 409 | The table was kept after a failed check, so a task may not read it yet. |
| `link_unusable` | 410 | The sign-in link was used, withdrawn, expired or is not known; `state` says which. |
| `mask_read_by_policy` | 409 | A row filter or column mask that someone the new mask is for made for themselves reads the column; the message names it. If it is still needed, an administrator creates it again before it is revoked. |
| `method_not_allowed` | 405 | The path does not take this method; `Allow` lists the ones it takes. |
| `metrics_token_required` | 401 | `/metrics` was asked without the [metrics token](metrics.md#who-may-read-them). |
| `metrics_unavailable` | 503 | The catalog database did not answer, so there are no [metrics](metrics.md) now. |
| `model_commit_task_only` | 403 | A model version is stored by its own task only. |
| `model_feature_columns` | 422 | The recorded columns are not the ones the feature tables have. |
| `model_feature_columns_added` | 409 | A feature table got columns while the task ran; run it again. |
| `model_feature_columns_unknown` | 409 | The columns a feature table had when it was read cannot be found. |
| `model_needs_record` | 422 | A model's task stored a version without a training record. |
| `model_pointer_not_found` | 404 | The model has no pointer of this name. |
| `model_read_not_an_input` | 422 | The training record names a parameter that is not an input of the asset. |
| `model_read_not_yours` | 422 | The training record names a query of another task or attempt. |
| `model_read_outside_input` | 422 | The training record names a query that read more than the input it belongs to. |
| `model_record_invalid` | 422 | The training record is malformed or over a limit. |
| `model_tracking_not_granted` | 403 | The task may not write the model's tracking tables. |
| `model_tracking_not_own` | 422 | A tracking table's name belongs to a table the model did not create. |
| `model_tracking_refused` | 403 | The version is stored, but its tracking rows were refused. |
| `model_training_set_changed` | 422 | The training set names other tables than the deployed project version does. |
| `model_version_pointed` | 409 | A pointer names the version, so it cannot be deleted. |
| `model_version_without_record` | 404 | The version was stored without a training record. |
| `name_reserved` | 422 | The name ends in two underscores and a word, which Lakana keeps for its own tables. |
| `no_checked_snapshot` | 409 | The check result names no snapshot to read rows from. |
| `no_model_version_yet` | 404 | The model has no stored version yet. |
| `no_passkey` | 409 | The account has no passkey to touch. |
| `no_worker` | 503 | No running worker could take the work. |
| `not_a_model` | 404 | The artifact is not a model. |
| `not_acceptable` | 406 | The server has none of the media types asked for. |
| `not_authenticated` | 401 | The token or browser session is missing, wrong, expired or revoked. |
| `not_found` | 404 | What the request names does not exist, or you may not know that it does. |
| `not_published` | 409 | The table's first build did not finish, or failed a check. |
| `oidc_off` | 409 | Sign-in through an identity provider is not set up. |
| `oidc_sign_in_refused` | 403 | The identity provider's sign-in was refused; `reason` says why. |
| `origin_not_allowed` | 403 | A browser sent the request from another site. |
| `passkey_refused` | 403 | The passkey ceremony failed; the session goes on. |
| `passkey_required` | 403 | Add a passkey first: the session came from a setup, invite or recovery link. |
| `payload_too_large` | 413 | The request body is larger than the server accepts. |
| `permission_denied` | 403 | Signed in, but not allowed to do this. |
| `policy_applies_to_you` | 403 | The change would take away a row filter or column mask that applies to you, now or, for a retention, later; an administrator makes it. |
| `policy_reads_masked_column` | 403 | The new row filter or column mask applies to you and reads a column masked for you; an administrator creates it. |
| `provider_sign_in_required` | 403 | This person signs in through the identity provider only. |
| `provider_step_up_required` | 409 | This person confirms by signing in at the identity provider again. |
| `repository_checks_open` | 429 | You have as many repository checks waiting or running as one person may. |
| `result_file_limit` | 429, 503 | Your own result files are still being prepared or downloaded (429), or the server prepares as many as it allows at once (503). |
| `result_gone` | 410 | The stored result was removed for good; run it again. |
| `result_page_limit` | 429, 503 | You already have a result page being prepared (429), or the server prepares as many as it allows at once (503). |
| `route_not_found` | 404 | The server has no such path: check the URL, or the server is older than the client. |
| `schema_mismatch` | 422 | The rows do not fit the table's schema. |
| `secret_binding_refused` | 403 | A secret may not be named or moved this way; `reason` says why. |
| `secret_use_refused` | 422 | The secret is not bound to this use; the message says what to do. |
| `server_busy` | 503 | The request waited for its turn in vain and nothing of it was carried out; send it again after `Retry-After`. |
| `session_ended` | 401 | The browser session ended; `reason` says why. |
| `slow_down` | 429 | A command-line sign-in was asked about too soon. |
| `sql_refused` | 422 | The SQL is not allowed; the message says what and where. |
| `step_up_required` | 403 | The action needs a passkey touch within the last 15 minutes. |
| `storage_refused` | 502 | The storage refused the environment's credentials. |
| `storage_unavailable` | 503 | The storage did not answer. |
| `table_profile_not_found` | 404 | The table has no such profile. |
| `table_uploads_open` | 429 | You have as many open table uploads as one principal may; commit or abort one. |
| `token_only_route` | 403 | The route is for code with a token, not for a browser session. |
| `too_many_attempts` | 429 | Too many sign-in attempts from this address, or wrong codes for this account. |
| `too_many_requests` | 429 | Another limit of requests. |
| `unsupported_media_type` | 415 | The request body is of a type the route does not take. |
| `unsupported_picture` | 415 | The picture is not a JPEG, PNG or WebP. |
| `unsupported_table` | 500 | Lakana cannot read this object as a table, or one of the table's metadata files is damaged; the message says which. |
| `upload_commit_running` | 409 | The upload's commit still runs; send it again later for its result. |
| `upload_outcome_unknown` | 409 | The upload's commit was interrupted; look at the table before sending the rows again. |
| `write_outcome_unknown` | 500 | Whether the write landed is not known; look at the table before writing again. |

## The routes, by area

These pages are generated from the OpenAPI document, one page per area of the API, and list each
route with its parameters, its request body and its answers.

<!-- generated:begin rest-pages -->
- [Environments](rest/environments.md): 14 routes
- [Namespaces](rest/namespaces.md): 6 routes
- [Queries](rest/queries.md): 7 routes
- [Saved queries](rest/saved-queries.md): 6 routes
- [Tables](rest/tables.md): 34 routes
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
- [Usage](rest/usage.md): 1 route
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
