# Export and keep the audit log

After this guide you know what Lakana's audit log records and what it does not, you can copy the
log out of the instance into files on a schedule, you have a person or service account that may
read it and nobody else does, and you know what the log does not protect against. You need an
administrator's profile (the `ADMIN` role, which holds the right to read the log), the `lakana`
CLI and, for the schedule, a machine with `cron` or another scheduler.

Lakana describes what it records here. It is a record kept by the instance, not an
audit certificate: whether it meets a rule you must follow is for you and your auditor to judge.

## What the log records

Each event has a time, the principal it is attributed to, a type, the object it concerns
(environment, namespace, table) and a `detail` that depends on the type. The types are listed
in the `AuditEventType` of `lakana_core.models`; in groups, after
[which token acted](#which-token-acted) below:

| Group | Events |
|---|---|
| Sign-in | `AUTHENTICATION_SUCCEEDED`, `AUTHENTICATION_FAILED`, `OIDC_TOKEN_EXCHANGED`, `OIDC_EXCHANGE_REFUSED`, `SESSION_STARTED`, `SESSION_ENDED` (`detail.reason` says why), `SIGN_IN_LINK_*`, `PASSKEY_*`, `SIGN_IN_OIDC` and `SIGN_IN_OIDC_REFUSED` (`detail.reason` says why; a sign-in through the identity provider), `SIGN_IN_CLI_APPROVED`, `SIGN_IN_CLI_DENIED`, `SIGN_IN_CLI_REFUSED` (`detail.reason` says why) and `SIGN_IN_CLI_TOKEN_ISSUED` (`lakana login` confirmed or refused in a browser, a refused code, and the token; `detail.requested_from` is the address that started a `--device` sign-in, `detail.peer` the one that collected the token), `SIGN_IN_SETTINGS_CHANGED` (an administrator's change; with `detail.source` `start-up`, a server that started with another `LAKANA_OIDC__ISSUER`, with `detail.links_not_counted`, and `detail.first_record` on a database's first record) |
| Refusals | `AUTHORIZATION_DENIED`, `PROTECTED_WRITE_DENIED`, `CODE_INTEGRITY_FAILED`, `CONNECTION_CREDENTIAL_REFUSED` |
| Access | `GRANT_CREATED`, `GRANT_REVOKED`, `GROUP_*`, `PRINCIPAL_*` (among them `PRINCIPAL_OIDC_LINKED` and `PRINCIPAL_OIDC_UNLINKED`, a link to the identity provider; `detail.reason` says why one was undone), `PAT_*`, `TASK_TOKEN_*`, `ACCESS_APPLIED`, `MANAGED_SCOPE_OVERRIDDEN`, `BOOTSTRAP_ADMIN_RESTORED`, `CI_TRUST_RULE_*` |
| Policies | `ROW_FILTER_*`, `COLUMN_MASK_*` |
| Secrets and connections | `SECRET_*`, `CONNECTION_*`, `PACKAGE_INDEX_*`, `REPOSITORY_*` |
| Environments, namespaces and tables | `ENVIRONMENT_*`, `NAMESPACE_CREATED`, `NAMESPACE_DROPPED`, `NAMESPACE_RENAMED`, `TABLE_CREATED` (an external table registered), `TABLE_RENAMED`, `TABLE_WRITE`, `TABLE_APPENDED`, `TABLE_SCHEMA_CHANGED`, `TABLE_MAINTAINED`, `TABLE_COMPACTED`, `TABLE_DROPPED`, `TABLE_UNDROPPED`, `TABLE_REBUILT`, `TABLE_PURGED`, `TABLE_ROLLED_BACK`, `TABLE_RETENTION_*`, `TABLE_KEPT*`, `TABLE_DESCRIBED`, `COLUMN_DESCRIBED`, `TABLE_LOCATION_ABANDONED`, `ORPHANED_LOCATIONS_DELETED` |
| Code and runs | `DEPLOYED`, `DEPLOY_DRY_RUN`, `ROLLED_BACK`, `UNDEPLOYED`, `CREDENTIAL_ROTATED`, `RUN_*`, `RUN_AS_*`, `BREAK_GLASS_WRITE`, `CHECK_FAILED`, `JOB_*`, `NOTIFICATION_*` |
| Queries | `QUERY_COMPLETED` (also for a query that failed: `detail.status` says), `QUERY_CANCELLED`, `QUERY_RESULT_EXPORTED` (a whole result downloaded as Arrow, CSV or a spreadsheet: the query, `format`, `rows` and `size_bytes`; not a JSON page, nor a pipeline task reading its inputs as Arrow) |
| Saved queries | `SAVED_QUERY_CREATED`, `SAVED_QUERY_UPDATED`, `SAVED_QUERY_DELETED` (the environment is the securable; `detail` holds the saved query's `id`, `name`, `visibility` and `owner`, never its SQL; a refused change writes none) |
| Artifacts | `ARTIFACT_*`, among them `ARTIFACT_UPLOAD_ABORTED` (an upload withdrawn before its commit), `MODEL_VERSION_ADDED` (a model version stored, with its format and whether loading it runs code), `MODEL_POINTER_MOVED` (a deploy or rollback set, moved, claimed or removed a model pointer such as `champion`, or an undeploy removed one, with the commit and who did it), and `MODEL_AB_TEST_CHANGED` (a deploy or rollback started, widened or narrowed, ended or resumed an A/B test of a model, or an undeploy ended one, with the share of entities that changed arm) |
| Reading the log and other people's activity, and listing a folder of `raw/` | `ACTIVITY_VIEWED` (`detail.view` says which: `queries`, `table_readers`, `audit_log` or `raw_files`) |
| Reading the file that defines a table, or a view's SQL | `SOURCE_VIEWED` (repository, path and commit; once per person, token, file and commit per hour. For a view's SQL, `view_sql_sha256` instead, once per person, token and text per hour, withheld from readers without `READ_QUERY_TEXT`) |

### Which token acted

`token_key_id` is the key id of the personal access token the principal was signed in with: the
middle part of the token (`lakana_pat_<key id>_<secret>`), as `lakana token list` shows it. The
secret is never stored. The table of `lakana audit list` shows it when the terminal is wide enough,
`--output json` always. It tells two tokens of one person apart, so give an agent or a script a
token of its own and its events are no longer mixed with yours. A query, deploy or run keeps the
key id of the token that started it, so the events its worker writes later carry it too, those of the
run's SQL tasks and checks included.

It is empty (`null`) for:

- an event of a **browser session**, a **CI token** or a **task's own token**. The events that
  issued such a credential say more: `SESSION_STARTED`, `OIDC_TOKEN_EXCHANGED` and
  `TASK_TOKEN_MINTED`;
- the **tasks of a run that writes as somebody else** than the person who started it, such as the service
  account of a protected environment: that account did not use the token. `RUN_STARTED` has it, and
  names the run (`detail.run_id`) and the account (`detail.run_as`);
- a run that a **schedule** started, and an event of nobody, such as a failed sign-in;
- the end of a connection test. Its `detail.test_id` leads to the start, which names the token;
- every event written before the release that added the field. The log is not filled in afterwards.

What the log does **not** record:

- **A table's rows read, by whom, row by row.** A query is one `QUERY_COMPLETED` event with the
  tables it touched and the number of rows it returned. Loading a table through the Iceberg REST
  catalog is no event, and neither is listing tables, namespaces or environments. A task's write
  whose worker died without evidence of a commit ends failed and has no `QUERY_COMPLETED` event.
- **Creating a managed table, renaming a table, or changing a namespace's properties.** The code
  of these operations writes no event. Creating and dropping a namespace and registering an
  external table do (`NAMESPACE_CREATED`, `NAMESPACE_DROPPED`, `TABLE_CREATED`), as do the other
  changes in the table above.
- **A data commit by an Iceberg client** that Lakana did not make as a write of its own: there is
  no event for the commit. A commit that removes or replaces a column is recorded as
  `TABLE_SCHEMA_CHANGED`.
- **All of a burst of refusals.** To keep the log bounded, an `AUTHORIZATION_DENIED` past
  `LAKANA_AUDIT__DENIALS_PER_PRINCIPAL_PER_MINUTE` (30 by default) per principal per minute is
  refused but not written to the table; it goes to the process log, and the next event says how
  many were left out. The first refusal of each action is always written.
- **Reading other people's events, when switched off.** `LAKANA_AUDIT__VIEWS_ENABLED=false` stops
  the `ACTIVITY_VIEWED` events (`true` by default); the window is `LAKANA_AUDIT__VIEW_WINDOW_MINUTES`.
  It never stops `SOURCE_VIEWED`: a read of a deployed file is always recorded, with the same window.
- **Each successful sign-in.** One per token every 15 minutes (`LAKANA_AUDIT__SIGN_IN_WINDOW_MINUTES`;
  `0` records every request), with the number of those left out in `detail.suppressed`.
- **Query text, unless you keep it.** `LAKANA_AUDIT__QUERY_TEXT` is `full` by default; `hash` stores
  the SHA-256 and the length, `off` nothing. A change applies to new events only.
- **What happens outside Lakana:** a person with the database password, or the storage keys, or
  `docker` on the machine, acts without Lakana's API and so without an event. See "What the log
  does not protect against".

The details of the settings are in [Settings](../reference/settings.md) and
[Lists and audit](../reference/lists.md#audit); the reasons for each rule are in
[Security](../explanation/security.md#what-the-audit-log-records).

## Who may read the log

Reading needs the right `READ_AUDIT_LOG` on the instance, which the `ADMIN` role holds. Seeing the
SQL text of **other people's** queries and the watermarks of their writes needs one more right,
`READ_QUERY_TEXT`, which no role holds: without it an export shows each query as its SHA-256 and
length. Decide whether your export needs the text; if it does, grant `READ_QUERY_TEXT` to the one
account that exports, and keep the files as protected as the tables they were queried from.

Give the export its own service account, with only the right to read the log:

<!-- source: docs/examples/audit-export/run.sh#auditor -->
```bash
lakana principal create auditor --type SERVICE_ACCOUNT
lakana grant create --kind INSTANCE --principal auditor --action READ_AUDIT_LOG
lakana token issue auditor audit-export
```

The last command prints the token once. Keep it where only the scheduled job can read it.

Reading other people's events is itself recorded, unless `LAKANA_AUDIT__VIEWS_ENABLED=false` (`ACTIVITY_VIEWED`, once per person, token and view per
hour), and if that event cannot be written the read is refused. Take the right away from a person
with `lakana grant revoke`. `lakana access explain NAME` shows what a principal may do.

## Read the log in the web interface

An administrator reads the log in **Settings › Audit log**: the events, newest first, 50 at a
time with **Show more**. Press **When** to see the oldest first. Narrow the list by **Who** (a
principal's name), **Event** (a type such as `GRANT_CREATED`; the field suggests the types),
**Environment** and **Period** (the last 24 hours, 7 or 30 days, or all time; the last 30 days
at first). The filters and the order stay in the page's address, so a link opens the same list.
**Show details** opens an event's `detail`, after the key id of the token if there was one: of another person's event, without
`READ_QUERY_TEXT`, a query's text reads "Hidden: SHA-256 …, N characters" and a withheld value
"Hidden". Reading the list is recorded as `ACTIVITY_VIEWED`, as with `lakana audit list`.

The page shows what the server sends and keeps nothing; to keep the log, export it as below.

The page is listed only for an administrator. Someone who holds `READ_AUDIT_LOG` and nothing
more, such as the `auditor` account above, does not get it and reads the log with
`lakana audit list` or `GET /api/v1/audit-events`.

## Export the log

`lakana audit list` pages through the events, newest first. With `--output json` each event
carries its `detail`; the default table drops it. `--all` follows every page:

<!-- source: docs/examples/audit-export/run.sh#export-all -->
```bash
lakana --output json audit list --all > audit-all.json
```

The file is one JSON object: `items` holds the events, and `next_cursor` is `null`, because `--all` reads
every page. These are the two events of one type in a new instance:

<!-- output: audit-export#one-event -->
```text
{
  "items": [
    {
      "id": "<uuid>",
      "occurred_at": "<timestamp>",
      "principal_id": "<uuid>",
      "event_type": "PRINCIPAL_CREATED",
      "securable_kind": null,
      "securable_environment": null,
      "securable_namespace": null,
      "securable_table": null,
      "detail": {
        "principal": "auditor",
        "type": "SERVICE_ACCOUNT"
      },
      "event_type_raw": "PRINCIPAL_CREATED",
      "token_key_id": "<key id>"
    },
    {
      "id": "<uuid>",
      "occurred_at": "<timestamp>",
      "principal_id": "<uuid>",
      "event_type": "PRINCIPAL_CREATED",
      "securable_kind": null,
      "securable_environment": null,
      "securable_namespace": null,
      "securable_table": null,
      "detail": {
        "principal": "admin",
        "type": "USER"
      },
      "event_type_raw": "PRINCIPAL_CREATED",
      "token_key_id": null
    }
  ],
  "next_cursor": null
}
```

Narrow it with `--since` and `--until` (ISO 8601, UTC when there is no offset; both ends
are included), `--event-type`, `--kind connection`, `--env`, `--principal-id` and
`--token-key-id` (everything done with one personal access token)
([the command](../reference/cli/lakana-audit.md#lakana-audit-list)). A period with no events has an empty `items`:

<!-- source: docs/examples/audit-export/run.sh#export-period -->
```bash
lakana --output json audit list --since 2020-01-01 --until 2020-02-01 --all > audit-2020-01.json
```

Count what you got:

<!-- source: docs/examples/audit-export/run.sh#check-count -->
```bash
python3 -c 'import json; print(len(json.load(open("audit-all.json"))["items"]), "events")'
```

Without the CLI, the route is `GET /api/v1/audit-events` (the
[REST API reference](../reference/rest-api.md)). It takes `event_type`, `kind`, `environment`,
`principal_id` (or `principal_name`, a principal's name), `token_key_id`, `since`, `until`, `sort` and `order`
(`desc`, the default, or `asc`), `limit` (1 to 1,000, 100 by default) and `cursor`; each event also
carries `principal_name`, the name of its principal. The body is
`{"items": [...], "next_cursor": ...}`; send the same filters with the `next_cursor` of the last
page until it is `null`. It answers `403` without `READ_AUDIT_LOG` and `503` when a read that must
be recorded could not be.

`event_type_raw` is the type as stored, normally the same as `event_type`. After going back to an
older release, an event that the newer release wrote under a type the older one does not know is
listed with `event_type` `UNKNOWN` and the newer release's name for it in `event_type_raw`, so the
list still answers and no event is left out. `--event-type` (and `event_type`) takes only the
types this release knows, so it cannot select such an event; read them without that filter. The
table output of `lakana audit list` shows such an event as `UNKNOWN (<type as stored>)`.

## Export every month, and keep the files

The script below writes one file per calendar month (UTC) and the SHA-256 of that file.
Run it after the month has ended, so the file is complete:

<!-- source: docs/examples/audit-export/export-month.sh -->
```bash
#!/usr/bin/env bash
# Usage: export-month.sh YYYY-MM
# Writes audit-YYYY-MM.json (every audit event of that month, UTC, as JSON with its detail)
# and its SHA-256 in audit-YYYY-MM.json.sha256. Needs the `lakana` CLI signed in as someone
# who holds READ_AUDIT_LOG, and python3.
set -euo pipefail
month=${1:?usage: export-month.sh YYYY-MM}
since="$month-01T00:00:00+00:00"
until=$(python3 - "$month" <<'PY'
import sys
from datetime import datetime, timedelta, timezone
year, month = map(int, sys.argv[1].split("-"))
first = datetime(year + month // 12, month % 12 + 1, 1, tzinfo=timezone.utc)
print((first - timedelta(microseconds=1)).isoformat())
PY
)
lakana --output json audit list --since "$since" --until "$until" --all > "audit-$month.json"
sha256sum "audit-$month.json" > "audit-$month.json.sha256"
```

<!-- source: docs/examples/audit-export/run.sh#month -->
```bash
./export-month.sh 2026-10
```

To run it on the second day of each month at 03:00 for the month before, with the
service account's token (here `date` is GNU `date`; on macOS use another way to name last month):

<!-- not tested: a crontab line of the operator's machine; the script it runs is tested in the example audit-export -->
```bash
0 3 2 * * cd /srv/lakana-audit && LAKANA_URL=https://lakana.example.org LAKANA_TOKEN="$(cat /etc/lakana-audit.token)" ./export-month.sh "$(date -u -d 'last month' +\%Y-\%m)"
```

(In a crontab `%` ends the command, so it is written `\%`.) `LAKANA_URL` and `LAKANA_TOKEN`
together stand in for a profile; the CLI refuses to start if only one is set.

Then keep the files for as long as you must keep them. Lakana does not delete audit events: the
code has no way to remove or change one, and a table of events only grows. So the retention
period is a rule for your copies. Some practical points:

- **Copy the files off the machine,** to storage that is not the instance's own and that the
  people who run the instance cannot change. Lakana has no such storage.
- **Keep the checksum files** apart from the exports. A later match shows the file was not changed
  by accident or since; it is not protection against someone who can change both.
- **Back up the catalog** as well (the database holds the log): [Backups](deploy-with-compose.md#backups).
  Restoring an old backup brings back an old log, and the events after that backup are lost with the
  lost state. Exports of the months since the backup are then the only copy.
- **Plan for the size.** A busy instance writes events for each query and each run, and the table is
  never pruned. Lower what it writes with the settings above if the volume is a problem, knowing
  that those events are then not recorded.

## What the log does not protect against

**The audit log has no tamper-evidence yet.** Events are append-only in the sense that Lakana's
code offers no way to change or delete one (`AuditService` has no update or delete method), and
the API has no route for it. But the log is rows in a Postgres table: nothing in the database
stops a person with the database password from changing or deleting rows, no event would record
it, and nothing in the exported files would show it afterwards. Integrity protection, which would
make a change detectable, is not part of v1.0.0; it is planned for after it ([#495](https://github.com/lakana-labs/lakana/issues/495)). Until then:

- Restrict who holds the database password (`POSTGRES_PASSWORD` in the bundle's `.env`) and the
  machine's `docker` access, as you restrict the right to read the log.
- Export on a schedule to storage you trust more than the instance, so a change in the instance
  can be found by comparing the exports with the log.
- Do not describe the log to others as tamper-proof. It is not.

Next: [What leaves the machine](../explanation/what-leaves-the-machine.md) says where the log and
the other state are stored; [Security](../explanation/security.md) says what each right allows.
