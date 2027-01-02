# Upgrade policy

This page says what to expect when you move to a newer Lakana release, and what every upgrade
asks of you. It describes what is true today, before v1.0.0. For what stays compatible from
v1.0.0, see [The stability promise](../reference/stability.md); for what the maintainer
promises and does not promise, see [Support](support.md).

## Versions

- Lakana is at 0.x. The four packages (`lakana`, `lakana-core`, `lakana-server` and
  `lakana-worker`) share one version, and the server, the worker and the CLI of one release belong
  together.
- **A minor release (0.N.0) may contain breaking changes**, until v1.0.0. A breaking change in a
  commit makes the next release a minor one, not 1.0.0.
- **A patch release (0.N.P) is for fixes** and is not meant to break anything. For the platform
  REST API a check enforces it: a breaking change of the API cannot land unless it is marked
  breaking, and a marked change makes the next release a minor one ([The REST API as a
  contract](../reference/rest-api.md)). Elsewhere nothing technical stops a breaking change from
  landing in a patch release: a change counts as breaking only when its author marks it so. Read
  the changelog entry of every release you skip.
- Fixes go into the latest release only (see [Support](support.md)). Upgrade first, then report.

## Where a breaking change is announced

- **The changelog.** Each release in
  [`CHANGELOG.md`](https://github.com/lakana-labs/lakana/blob/main/CHANGELOG.md) has a section
  "BREAKING CHANGES" when it breaks something. Each entry says what changed and how to migrate.
  Read it before you upgrade, for every release between yours and the new one.
- **A how-to page, when a release needs steps.** A short entry cannot carry an order of steps and
  a way back, so such a release has its own page. [Upgrade to the release with
  artifacts](../how-to/upgrade-to-artifacts.md) is the example.

## What every upgrade asks

1. **Back up first.** Take the Postgres dump and the storage backup of
   [Backups](../how-to/deploy-with-compose.md#backups).
2. **Upgrade the server and every worker together.** A worker of another release refuses some
   tasks. Do not leave an old worker running next to the new
   server.
3. **Run the database migrations before the new server starts.** The Compose bundle does that: its
   `migrate` service runs first, and the server and the workers wait for it, when you run
   `docker compose pull && docker compose up -d --wait` as in
   [Upgrading](../how-to/deploy-with-compose.md#upgrading). A local instance
   (`lakana server start --local`) migrates when it starts.
4. **Read the changelog entries**, and do what each says.

For a Compose bundle of 0.26.0 or later, `lakana bundle upgrade` does the first three, verifies the images, and
names what the releases on the way ask of you ([Upgrading](../how-to/deploy-with-compose.md#upgrading)).
For Lakana installed as a package, install the new version (`uv tool upgrade lakana`, or `pip install --upgrade lakana`
in its environment) and start the instance again.

## What every minor release asks of projects with Python assets

Before v1.0.0 the `lakana` in a project's `uv.lock` must have the same minor version as the
instance. After every minor upgrade, in each project that has a Python asset (a `.py` file under
`assets/`):

1. In `pyproject.toml`, pin `lakana[assets]` to the new version.
2. Run `uv lock`.
3. Commit `pyproject.toml` and `uv.lock`, and deploy the project again.

Until then, each of that project's Python tasks fails with a message that ends like this, after
naming the two versions:

<!-- output -->
```text
This project version was deployed for another platform version: update the lock and redeploy.
```

A project with only SQL assets is not affected. A patch release does not ask for this. The full
steps, with the commands, are in
[Upgrade to the release with artifacts](../how-to/upgrade-to-artifacts.md#the-order), step 5.

This step is a known cost. [Issue 73](https://github.com/lakana-labs/lakana/issues/73) looks at
reducing it. From v1.0.0 a project may lock an older minor version than the instance's
(within its major version), so a worker upgrade no longer asks for this step ([Versions that
work together](../reference/stability.md#versions-that-work-together)).

## When a dependency's new release breaks Lakana

Lakana uses other Python packages, such as `sqlglot` and `pyiceberg`. A `pip` or `uv` install
looks up the newest allowed version of each one when you install, so a release of such a package
that came out after the Lakana release you installed can break it, even though that Lakana
release worked the day it was published. Lakana limits the versions of the packages it depends
on most, and a daily test run looks for breaks, but one can still get through. The container
images are not affected: they install exactly the versions that were tested.

If Lakana fails after a fresh install with an error that names another package (a missing or
unexpected argument, for example), pin that package to the version before the one that broke. Use
`pip`, `uv`, or a constraints file that keeps the pin for every later install:

<!-- not tested: needs a package version that is known to be good -->
```bash
pip install "lakana[server]==0.13.0" "sqlglot==30.21.0"

uv pip install "lakana[server]==0.13.0" "sqlglot==30.21.0"   # inside the virtual environment, or add --system

echo "sqlglot==30.21.0" > constraints.txt
pip install -c constraints.txt "lakana[server]==0.13.0"
```

Replace the versions with yours: `pip freeze` lists what is installed, and the package's page on
PyPI lists its earlier releases. Then [open an issue](https://github.com/lakana-labs/lakana/issues)
with the package, the version that broke and the error. A release of Lakana that is already
published cannot be repaired, so the fix comes in a new release, and you can remove the pin then.

## Going back

A downgrade is not generally supported. No `lakana` command downgrades an instance (`lakana bundle upgrade` starts the
old release again only when the database was not changed). The way back
that always exists is to restore the backup you took before the upgrade, with
[After a restore](../how-to/deploy-with-compose.md#after-a-restore), on the previous image: it
loses everything changed since. For the release with artifacts, a manual downgrade of the database
migration also exists, and its page says what it loses: see
[Going back](../how-to/upgrade-to-artifacts.md#going-back).

After going back to an older release, the audit log can hold events of a type that only the newer
release knows. The older release still lists them: `event_type` is `UNKNOWN` and `event_type_raw`
holds the newer release's name for the type (from the release that added `event_type_raw` on).

## What v1.0.0 changes

v1.0.0 is the freeze of every public surface (#966): the REST API, the SDK, the CLI, the project
files, the settings, the stored formats and the MCP tools. The [roadmap](roadmap.md) plans it:
the breaking changes are made before it, in the stable-contract milestone, and the upgrade and
backup documentation is written in the release-readiness milestone. From then on these surfaces
stop changing in ways that break your code. [The stability promise](../reference/stability.md)
says what that means for each surface, how a removal is announced, and which versions of the
client, the server and a project's lock work together. This page has nothing more to say about it
yet.

## Upgrade notes of the last releases

Each cell is a summary. The page named in the last column has the detail. The changelog has an entry for every release from 0.12.0 on; earlier releases were developed before the repository was public and have none.

| Release | What it asks | Where |
|---|---|---|
| 0.29.0 | Migrations `0113` and `0114`, both quick: two new tables and a few empty columns. Each locks a table for a moment, so run them when no backup or long read of the database is under way. **Breaking:** a query may now use half of its worker's memory limit instead of 1 GB; set `LAKANA_QUERY_LIMITS__MEMORY_LIMIT` to `1GB` to keep the old size. **Before the upgrade**, decide about old query results: stored results of queries are deleted after 30 days, also those from before the upgrade, unless every worker has `LAKANA_QUERY_RESULTS__KEEP_DAYS` set. A `LAKANA_LAUNCHER__EGRESS_REFUSED` of only blanks or commas stops the launcher. Tables with structs, lists or maps whose inner fields were renamed or have special characters in their names are checked more strictly. Upgrade the server and every worker together. Coming from an earlier release than 0.28.0, do what the rows between ask first. | [Notes for 0.29.0](#notes-for-0290) |
| 0.28.0 | Migrations `0111` and `0112`, both quick: an empty column and an empty table. `0111` waits for long reads and backups of the database, and holds up what comes after it, so run it when none is under way. Let table writes that are being committed finish before you replace the server. **Before the upgrade**, raise a worker's memory limit that is below 512 MB. A server works on 20 requests at a time and answers `503` when one waits longer than 10 seconds, and it opens up to 25 connections to PostgreSQL. One account holds at most half of the upload and download slots: raise `LAKANA_APPEND__MAX_CONCURRENT` if a service account writes to more than 2 tables at once. In a Compose bundle you already have, add `ulimits` to the server and the workers, and the three lines that let large queries use the disk. Upgrade the server and every worker together. Coming from an earlier release than 0.27.0, do what the rows between ask first. | [Notes for 0.28.0](#notes-for-0280) |
| 0.27.0 | Migration `0110`, adding only an empty column to four tables. It waits for long reads and backups of the database, and holds up what comes after it, so run it when none is under way. Upgrade the server and every worker together, and before the CLI and the SDK; those of 0.26 keep working. The audit log names the personal access token that was used, from the upgrade on. The new MCP server for AI agents runs only where someone starts it. Coming from an earlier release than 0.26.1, do what the rows between ask first. | [Notes for 0.27.0](#notes-for-0270) |
| 0.26.1 | No migration. pyarrow 27 is needed, in the Python SDK too. New Parquet files use version 2 data pages: check other programs that read them. JSON files with lines over 1,000,000 bytes, `NaN`, `Infinity` or whole numbers beyond 64 bits are refused by `lakana load` and when an external table is created. Coming from 0.25.0 or earlier, do what the 0.26.0 row asks first. | [Notes for 0.26.1](#notes-for-0261) |
| 0.26.0 | **Many breaking changes, collected in this release. Follow the steps in order**, and upgrade to 0.25.0 first. **Before the upgrade:** run `lakana-server check-upgrade` from the new image while 0.25.0 still runs, because the upgrade stops while the database holds old forms; correct and deploy SQL that puts an alias or a clause other than `ORDER BY`, `LIMIT` or `OFFSET` on a `VALUES` list, which that command does not find and which fails from the upgrade on; see who needs `ADMIN` for changes it now guards; and prepare scripts and programs, because lists, errors, values, exit codes, the `json` message of a job, and names in the CLI and the SDK change. **In the upgrade:** replace a bundle's `compose.yaml` before you rename settings in `.env`; a setting is refused under its old name. The web interface is on by default. Migrations `0108`, which rewrites the trigger of past runs and takes longer the more runs there are, and `0109`, which adds only empty columns. Upgrade the server, every worker, the CLI and the SDK together: a 0.25 client is refused. **After it:** a deploy refuses `properties:` and other old keys of the project files. | [Notes for 0.26.0](#notes-for-0260), [What to do, in order](#what-to-do-in-order), [The upgrade stops while old forms are left (breaking)](#the-upgrade-stops-while-old-forms-are-left-breaking), [A `VALUES` list (breaking)](#a-values-list-takes-only-order-by-limit-and-offset-breaking), [One name for each setting (breaking)](#one-name-for-each-setting-breaking) |
| 0.25.0 | Migrations `0095` to `0107`, adding only empty tables, indexes, and columns that need no filling. **Breaking:** a new table, view, artifact or asset name may not end in two underscores and a word (`x__params`); existing ones work until 1.0.0. Upgrade the server before the CLI and the SDK: a newer client is refused in words. Upgrade the server and every worker together. New or stricter limits: SQL that takes too many steps, large query results (`ENUM` labels now count in every row) and large merges are refused. Split an asset whose column lineage is too long to trace before its project's next deploy. The images carry uv 0.14, which refuses some broken packages that 0.13 installed. A refused read or write of a Python asset fails with `permission_denied`, not `build_failed`, once its project locks the new `lakana`: change alerts that match the old code. | [Notes for 0.25.0](#notes-for-0250), [Table names that end in two underscores and a word (breaking)](#table-names-that-end-in-two-underscores-and-a-word-are-lakanas-breaking), [SQL that takes too many steps](#sql-that-takes-too-many-steps-to-process-is-refused), [Query results are bounded](#query-results-are-bounded-at-their-decoded-size), [Stricter about broken packages](#building-a-projects-environment-is-stricter-about-broken-packages) |
| 0.24.0 | Migrations `0092` to `0094`, adding only empty tables, indexes, and columns that need no filling. Upgrade the server and every worker together. **Breaking:** a new API token expires, after 90 days by default and at most (an administrator can raise the maximum); tokens you already have keep working. Replace a new token stored in a script or in CI before it expires. Rename a name with a dot inside one part: queries of its tables are refused until then, and the server lists each one in its log at start. A deploy warns of a project file that looks like it holds a credential, and after the upgrade the workers scan the project versions deployed before: rotate each credential listed under **Needs your attention**. Until a version is scanned, the texts of its files are not shown. | [Notes for 0.24.0](#notes-for-0240), [New API tokens expire after 90 days (breaking)](#new-api-tokens-expire-after-90-days-breaking), [Rename a name with a dot](#rename-a-name-with-a-dot-inside-one-part-queries-of-its-tables-are-refused-until-then), [A project file that looks like it holds a credential](#a-deploy-warns-of-a-project-file-that-looks-like-it-holds-a-credential) |
| 0.23.1 | 0.23.0 was tagged but never published: its release stopped before publishing, so no 0.23.0 package or image exists. 0.23.1 carries all of 0.23.0 plus one fix: after a run is cancelled, the keyboard focus moves to the run's heading (in Safari it could be left on the page). Coming from 0.22.0, do what the 0.23.0 row asks; nothing else. | [Notes for 0.23.0](#notes-for-0230) |
| 0.23.0 | Migrations `0069` (browser sign-in: links, sessions, passkeys; marks the server operator's `bootstrap` token) to `0091`, most adding only empty tables, columns or indexes: `0070` (who has ever held instance ADMIN), `0071` (a worker's memory), `0072` (what the interface remembers per person: everyone sees the tour once), `0073` (profile pictures), `0074` (repository checks and deploy keys), `0075` (a table's rows, last write, last read and health; every managed table's size is unmeasured until the hourly sweep measures it again), `0076` (a query run's preview and applied masks), `0077` (the files of each deployed project version; "Defined in" answers `not_recorded` until a project's next deploy), `0078` and `0079` (indexes), `0080` (keeps the oldest of identical grants and revokes the copies, each with a `GRANT_REVOKED` event; nobody's access changes), `0081` (a query run's origin, set for every existing run in one statement that locks `query_runs`: upgrade at a quiet time), `0082` and `0089` (saved queries), `0083` (an index), `0084` (indexes that block writes to a large PostgreSQL `runs` table while they build), `0085` (the personal token behind a task token), `0086` (a secret's rotation time), `0087` (single sign-on links; going back unlinks everyone linked), `0088` (the connection a run failed on), `0090` (command-line sign-in grants) and `0091` (a deploy's commit subject). **Breaking:** an empty `LAKANA_OIDC__` or `LAKANA_CI_OIDC__` setting counts as not set, and a `LAKANA_OIDC__CLIENT_ID` or `LAKANA_OIDC__CLIENT_SECRET` without `LAKANA_OIDC__ISSUER` stops the server at start-up (set the issuer, or remove the client id and the secret); a proxy on the same host is no longer trusted for `X-Forwarded-For` or `X-Forwarded-Proto` (list it in `LAKANA_TRUSTED_PROXIES`), and with the web interface on a browser must use `LAKANA_UI__PUBLIC_URL` or a name in `LAKANA_UI__ALLOWED_HOSTS` (other hosts get 421) and a proxy in front of it must pass the `Host` header through; what a deployed project defines can be changed only in git (dropping, creating under a declared name, renaming, undropping onto it or replacing a project-built view answers 409: use `lakana table rebuild` or change it in git), and a signed-in browser must touch its passkey before a drop, a rebuild or an unrecoverable delete; expiring tables, namespaces, orphans, artifacts, row filters and column masks come 100 per page (follow `X-Next-Cursor` or `next_cursor`, and upgrade the CLI and the SDK with the server); a `uv.lock` whose index files lack a SHA-256, SHA-384 or SHA-512 hash or are named by a `file:` or other non-http(s) URL or a path, or whose `wheelhouse` package names a URL, is refused at deploy and before every run (run `uv lock` and deploy again); a grant identical to one in force is refused with 409; an Iceberg client may not set or remove a `lakana.*` table property; new names may not hold invisible or control characters or start or end with a space (namespaces, tables, views, artifacts, columns, repositories, groups, package indexes, secrets, tokens, principals, passkeys, and job names not yet deployed), every new name, a column's included, must be in Unicode NFC, new namespace, table and view names hold only letters, digits, `_`, `-` and inner spaces, and a new secret's name may not hold a space or `:` or be longer than 255 characters (the rule of the names that refer to it); a deploy refuses an asset file with a control character and no longer expands `$Format:…$`; a project version's and a view's SQL is shown only under the rules of a table's file (handle a missing `sql`; a version deployed before shows its assets' SQL to nobody until the next deploy); a task token ends with the personal token that minted it; `SORT BY` is refused (write `ORDER BY`, and recreate a view that holds it). Upgrade the server before the CLI and the SDK (CSV and xlsx results, `label_language`, the lists across environments), and every worker that takes pipeline work before you use repository checks. Files streamed to a `file://` storage root follow the umask: run the server and the workers with `umask 027`. If you set `LAKANA_BOOTSTRAP_ADMIN` and run `migrate` separately, give it the server's value; a setup link open at the upgrade stops working, and a `bootstrap` token you do not recognise should be revoked. The worker requires DuckDB 2.0.1 (a worker without internet access needs its `httpfs` extension first); `lakana-core` needs Pillow; the task images ship no `pip`, `setuptools` or `wheel`. An undeploy waits for a queued deploy or rollback. Consumers of the audit log and of Needs your attention must accept new event types, `UNKNOWN` and `deploy_failed`; `lakana grant list` and `lakana orphans` print other columns, and several refusals read differently. | [Notes for 0.23.0](#notes-for-0230), [An empty single sign-on setting counts as not set (breaking)](#an-empty-single-sign-on-setting-counts-as-not-set-a-client-without-an-issuer-stops-the-start-breaking), [What a project defines can be changed only in git (breaking)](#what-a-project-defines-can-be-changed-only-in-git-breaking), [Drop and restore a table](../how-to/drop-and-restore-a-table.md), [A browser asks for a passkey touch before a drop or an unrecoverable delete](#a-browser-asks-for-a-passkey-touch-before-a-drop-or-an-unrecoverable-delete), [A proxy is trusted for client addresses only when you list it](#a-proxy-is-trusted-for-client-addresses-only-when-you-list-it), [A new secret's name follows the rule of the names that refer to it](#a-new-secrets-name-follows-the-rule-of-the-names-that-refer-to-it), [Principal names and the operator's token](#principal-names-and-the-operators-token), [Query results as files: upgrade the server first](#query-results-as-files-upgrade-the-server-first), [Sign-in through an identity provider can be configured](#sign-in-through-an-identity-provider-can-be-configured), [Queries run on DuckDB 2.0.1](#queries-run-on-duckdb-201) |
| 0.22.0 | Migrations `0052` (marks a check result as generated), `0053` (a table's declared model and its references) and `0054` (what a task's check message was built from); a table's model appears after its project's next deploy. A `lakana` CLI or SDK of an earlier release fails on `lakana search` with a hit (`unexpected keyword argument 'model_kind'`): upgrade the CLI and the SDK. `key:` is allowed with every write mode. A project that declares `kind`, `grain`, `key`, `references` or `checks` (every project with a `write: merge` asset) deploys a version 9 manifest: upgrade the server and every worker together, before you deploy it. **Breaking:** `key:` generates the checks `key_unique` and `key_not_null`, and each `references:` entry a `ref_<column>` check: a hand-written check of the same name on that table is refused at deploy (rename it under `checks/`), and every `write: merge` asset gains key checks that block unless `checks.on_failure` says `warn` (deduplicate the key, or set `checks: key: warn` in its header); a merge keyed on a `float` or `double` column now fails its key checks (cast the key column to a decimal, integer or text type); generated checks count toward the 50 checks of a table, so a table close to the limit may be refused at deploy (remove or combine hand-written checks); a key has at most 8 columns, a merge key's included (shorten it); a referenced table of the project is built first, and when it fails or is set back the tables that reference it end `upstream_failed`; every deploy reads the root path `translations`, so a repository whose root already has a `translations` folder or file for something else is refused at deploy (rename it or move it out of the root); every deploy reads the root path `glossary`, so a repository whose root has a file named `glossary`, a folder named `glossary` in another case (such as `Glossary`), or a `glossary` folder for something else (with `.yml` files, subfolders, symlinks, or YAML files that are not glossary terms) is refused at deploy (rename or remove that content, or move it out of the root, before you upgrade). Migration `0055` (the lines of a deploy's error that other readers are not shown; null on every existing row, so an error stored before is shown whole to every reader). Migration `0056` (what a task's writes did to its table's columns). A job with `notify:` also sends the new event `columns_changed` when a run that succeeds removed or retyped a column: a receiver that knows only `failed` and `recovered` must ignore events it does not know. `lakana deploy --timeout` now exits 0 when the deploy succeeded but its job starts were not recorded by then (it exited 1 before, saying the deploy was still in progress); a CI pipeline that depends on the starts reads `job_starts` with `--output json`, where such a start is `pending`. The orphaned-locations routes answer 502 when the storage refuses the environment's credentials and 503 when it does not answer, instead of a bare 500. Migration `0057` (a table's declared measures, empty until the next deploy of a project that declares them). A project that declares `measures:` deploys a version 10 manifest: upgrade the server and every worker before you deploy it. `checks: takes only key and references` now reads `checks: takes only key, references and measures`. A project that declares `main_language`, a label or a translation deploys manifest version 11: upgrade the server and every worker before you deploy it. Migration `0058` (labels, translated texts and a user's language, empty until the next deploy of a project that declares them). Migration `0059` (the tries of a task's checks): a task whose checks never finish ends `failed` with the new code `checks_unfinished` after 5 more tries, instead of waiting for a cancel. A project may declare `layers:` in `lakana.yaml`: declare it only after the server and every worker run this release, because a worker of an earlier release refuses the key. Migrations `0060` (how a history run writes) and `0061` (the time of a reference). A project that uses `write: history` or a reference with `at:` deploys manifest version 12: upgrade the server and every worker before you deploy it. The medallion default of `layers:` lists `history` in gold's `write`; a project that pasted the earlier default keeps its own rules. A SQL write run now marks the snapshot it writes with the property `lakana.task-run-id`. Migration `0062` (the glossary, empty until a project with `glossary/` deploys). A project with a `glossary/` folder deploys manifest version 13: upgrade the server and every worker before you deploy it. Migrations `0063` and `0064` (a table's health signals and their effects). A project that declares `health:` deploys manifest version 14: upgrade the server and every worker before you deploy it. A job's existing `notify:` targets also receive messages with `"event": "health"`: a receiver must ignore events it does not know ([Choose what a table health signal does](#choose-what-a-table-health-signal-does)). Migration `0065` (the record of the files an incremental `files.read` read, empty until the next run). Migration `0066` (the field ids of row filters and column masks; the worker binds the existing ones). `files.read(since=...)` now reads a late file once if it is at most 24 hours older than the watermark (`lookback=`); the first run after the upgrade takes every file at or before the watermark as read, so nothing is read twice. Upgrade the server and every worker before the projects' `lakana`: an older worker sends no record, and `files.read` then reads as before. With `since=`, `max_files=` now counts only the new and late files a call reads; the files inside the lookback window, read or not, may number ten times `max_files` (at least 100,000): an asset with more files than that in its last 24 hours fails until you pass a shorter `lookback=` or raise `max_files=`. An incremental asset now refuses a file whose name is not UTF-8 or is longer than 1,024 characters, even with `since=None`: rename the file. Migration `0068` (a task attempt's and a query run's peak memory, processor time and bytes read: nullable columns, no action). To see these figures, add two lines to the launcher of a Compose bundle, upgrade the launcher with the workers, and lock Python projects again. Migration `0067` (the scopes an access file manages and the overrides of them: two empty tables, so no scope is managed until `lakana access apply` makes one). Once an apply has made a scope managed, every command, SDK method and route that changes access there is refused with 409 until an apply whose file no longer manages that scope releases it (or an administrator overrides with `--override-managed --reason`): a script that changes grants or policies in such a scope must move into the file ([Keep access in a reviewed file](../how-to/keep-access-in-a-reviewed-file.md), [The access file](../reference/access-file.md)). New worker setting `LAKANA_WORKER__EXTENSION_SOURCE`: `duckdb` (the default, as before) or `none`, which never downloads the `httpfs` extension and makes a worker whose extension directory lacks it refuse to start, naming the file to copy; set it only on a machine without internet access ([Install without internet access](../how-to/install-without-internet-access.md), [What leaves the machine](what-leaves-the-machine.md)). A table function other than `range`, `generate_series` and `unnest` in `FROM` is still refused, now with a message that says why and to load the data into a table first; `range()` is accepted in lineage. | [Notes for 0.22.0](#notes-for-0220), [Keep access in a reviewed file](../how-to/keep-access-in-a-reviewed-file.md), [Install without internet access](../how-to/install-without-internet-access.md), [Choose what a table health signal does](#choose-what-a-table-health-signal-does), [What a change breaks in other repositories](#what-a-change-breaks-in-other-repositories), [Row filters and column masks follow renamed columns](#row-filters-and-column-masks-follow-renamed-columns), [Late files are read once](#late-files-are-read-once), [Memory, processor time and bytes read of each attempt](#memory-processor-time-and-bytes-read-of-each-attempt), [Translated labels and descriptions (breaking)](#translated-labels-and-descriptions-breaking), [Generated checks](../reference/checks.md#generated-checks), [Declare a table's measures](#declare-a-tables-measures), [A run that removes or retypes a column says so](#a-run-that-removes-or-retypes-a-column-says-so), [Checks that never finish end the run](#checks-that-never-finish-end-the-run), [Layer rules](#layer-rules), [Keep the history of a dimension](#keep-the-history-of-a-dimension), [A business glossary (breaking)](#a-business-glossary-breaking) |
| 0.21.0 | Migrations `0049` (connections and their tests, the secret use `connection`), `0050` (the key of a merge run) and `0051` (the record of a deploy's job starts, and the CI trust rule setting `start_on_deploy_jobs`). **Breaking:** a REST client that reads every job trigger kind must ignore or handle the new `{"kind": "deploy"}` (a job with `on_deploy: true` starts after each deploy; CI trust rules opt in with `start_on_deploy_jobs`, off on every existing rule; upgrade the workers before you deploy such a job); a Python asset's parameter `ctx` is its context, never an input (rename such an input); an unusable `LAKANA_RUN__CA_BUNDLE` stops the worker, and local tasks trust Mozilla's roots plus that file instead of the system store; builds and tasks never reach a Docker gateway or `host.docker.internal` (list the host's other addresses in `LAKANA_EGRESS_REFUSED`); under the local runner a database connection test needs `lakana[assets]` next to the worker. Upgrade the launcher, `egress`, the task images (46.7 MB larger each) and the workers together, and the workers before you deploy connections or `write: append`/`merge`. Lock Python projects again: `lakana[assets]` gains six packages (about 19 MB of wheels). An http connection test that gets 5xx or 429 is `failed`. Python tasks need this release's server: a worker of this release next to an older server fails every Python task (`… holds no write of this attempt`). New: connections, task egress, the `lakana.ingest` helpers, `lakana load`, `lakana init --template`, `@asset(evolve_schema=True)` for a Python asset that replaces its table, and `LAKANA_INGESTION_ROOTS` in the bundle's `.env`. | [Notes for 0.21.0](#notes-for-0210), [Load data from a source](../how-to/load-data-from-a-source.md) |
| 0.20.0 | No migration. **Breaking:** the Compose bundle runs Python tasks in containers: replace `compose.yaml`, add four `.env` lines, Docker Engine 28 or later; budget `LAKANA_RUN__TASK_MEMORY` (2 GB) per worker; with the docker runner `LAKANA_RUN__HTTPS_PROXY`, `LAKANA_RUN__CA_BUNDLE` (accepted again from the next release) and an `http://` `LAKANA_RUN__INDEX_URL` are refused, and a registered index on another port than 443 needs a credential. A protected environment runs Python assets only on workers with `LAKANA_RUN__RUNNER=docker`, so no longer in local mode. | [Notes for 0.20.0](#notes-for-0200), [Run Python tasks in containers](../how-to/run-python-tasks-in-containers.md) |
| 0.19.0 | No migration. **Security fix**: upgrade the server and every worker. **Breaking:** queries run on DuckDB 2.0: `//` and `%` by zero fail (use `TRY` or `NULLIF`), an untyped `NULL AS x` in a write is refused (add a `CAST`), a table function's alias is its value, `price = 1.1` after a float-to-double widening matches only newer rows, some Parquet files from other writers may not read; the worker needs macOS 10.15 or glibc 2.27. A `PIVOT` lists its values; `CONNECT BY`, DuckDB-internal and sequence functions are refused; a query opens only the tables it reads. The worker stops at start-up on an unusable CA bundle; an unverifiable store certificate fails at once. | [Notes for 0.19.0](#notes-for-0190) |
| 0.18.0 | Migrations `0047` (CI trust rules and CI tokens) and `0048` (measured sizes), both adding only empty tables and columns. A new environment's storage root must be in the environment's scheme, name a bucket or container, and may not be `file:///`, contain `::`, or lie in another environment's files (422 with a root to use; existing environments are not changed). An allowed webhook host may no longer reach loopback or cloud metadata addresses, except the entry `localhost`. Log lines worth an alert end with `event=<code>`. Copy the new healthchecks from a fresh `compose.yaml`. The workers trim uv's package cache above 10 GiB (`0` keeps it untrimmed). `lakana init` writes CI files that deploy without a stored secret; `--ci-auth pat` for the old ones. | [Notes for 0.18.0](#notes-for-0180) |
| 0.17.0 | Migrations `0042` to `0046`. **Breaking:** a dropped table's files, and those of the tables of a deleted environment, are deleted after `LAKANA_TABLES__UNDO_DAYS` (7 days; restore with `lakana table undrop` or `lakana env restore`), and `DELETE /api/v1/environments/{name}` answers 200 with the environment; the first administrator's token is written to `LAKANA_BOOTSTRAP_TOKEN_FILE`, never to the log; ADMINs no longer see other people's SQL text or column values in the audit log until granted `READ_QUERY_TEXT`. Set `LAKANA_TABLES__UNDO_DAYS` the same on the server and the workers. A new storage root must be written canonically. Nothing expires unless retention is set. Sign-in events are written once per token every 15 minutes. | [Notes for 0.17.0](#notes-for-0170) |
| 0.16.0 | Migrations `0036` to `0041`. `GET /api/v1/grants` without a filter now returns every grant, in pages of 100 (follow `X-Next-Cursor`), and the principal and group lists come newest first, paged the same way. Filters and masks that exist are not checked again; a new one is type-checked when it is created. Descriptions appear after the next deploy; table readers count from the upgrade on; search finds the columns of existing tables once the sweep has filled them in (1,000 tables take about 20 hours). Upgrade the workers together with the server, so that every task failure gets its code. | [Notes for 0.16.0](#notes-for-0160) |
| 0.15.0 | Migration `0035` (a database check on a secret's use; it stops and names any inconsistent secret). While an environment has a storage secret, changing its storage options needs `MANAGE_SECRET` there as well as `MANAGE_ENVIRONMENT`; the Compose set-up attaches its storage secret to `dev` only together with the bundle's own options. A commit through the Iceberg REST catalog is refused when one of its manifest files is over 64 MiB. | [Notes for 0.15.0](#notes-for-0150) |
| 0.14.0 | Migration `0034` (binds each secret to one use). New images are `ghcr.io/lakana-labs/lakana`: change `LAKANA_IMAGE` in a bundle's `.env` before you pull. Replace the bundle's `compose.yaml`: SeaweedFS runs as two containers behind an S3 gateway, and `docker compose down` must come before `up`. A secret has one use (a package index, a repository, or its own environment) and is refused for any other; a secret the migration could not bind is bound by an administrator with `lakana secret bind`. | [Notes for 0.14.0](#notes-for-0140) |
| 0.13.0 | Migration `0033` (adds `schema_id` to row filters and column masks). Iceberg tables are read by field id: a renamed column keeps its data; a column dropped and added again, also by a type change with `evolve_schema`, is a new column whose older rows read as NULL; reads of a table whose nested fields were renamed or re-added, that has a column type Lakana cannot read, or whose column names differ only in letter case are refused. A commit through the Iceberg REST catalog that adds a data file without field ids is refused, as is one of more than 2,000 data files or one whose check takes over 60 seconds; files committed earlier without field ids read as NULL. A read under a row filter or column mask is refused when a column the policy uses was renamed or replaced since the policy was created: create the policy again for its column, then revoke the old one. A query that changes data is refused wherever the statement sits. Errors on reads under a row filter or column mask show a fixed message. | [Notes for 0.13.0](#notes-for-0130) |
| 0.12.1 | No migration. Columns qualified with the table's name work, also under a row filter or column mask. | [Notes for 0.12.1](#notes-for-0121) |
| 0.12.0 | Migrations `0020` to `0032`. Before you upgrade, check that an administrator can sign in. A grant of `MANAGE_GRANT`, `MANAGE_GROUP` or `MANAGE_TOKEN` as a single action no longer has an effect: only the `ADMIN` role does. A project whose `uv.lock` names a package index that is not registered, or a git or URL dependency, stops at its next run: an administrator registers the index, and the project declares it with `explicit = true`, is locked and deployed again. The worker ignores a project's `[tool.uv]` settings. Every query runs in a process of its own: a query past its time limit is ended, a query can be cancelled and can end as `CANCELLED`, and a worker over its memory limit ends its largest query or Python task before it stops itself. If you search the server's or the worker's log: a record of several lines now has `    | ` at the start of its later lines, control characters are written as escapes (a carriage return as `\x0d`), and uvicorn's level names have no colours. A query or a deploy that an earlier release left `RUNNING` for ever is ended within about a minute and shows `FAILED` with the cause `worker_lost` (a deploy shows `failed`); nothing is run again by itself. Stop every old worker before you migrate and start the new ones after: a worker of the earlier release does not register, so the new scheduler ends its queries and deploys after a lease. `lakana query list` and `lakana worker list` are new. With three or more workers that take ad-hoc queries, one user can have at most all but one of them busy at once (three workers: two queries running at once; four: three); the Compose bundle's default of two workers is not affected. Data quality checks are new, and a check can keep the data that failed it (`on_failure: keep`); a project can set the default of its checks in `lakana.yaml`: a project without a `checks/` directory runs unchanged, one with checks needs every worker upgraded with the server, and a commit through the Iceberg REST catalog that would leave a table with no current snapshot is now refused. `lakana check rows` shows the rows that a check found, and `lakana table maintain` removes the failed snapshot of a check after seven days. | [Notes for 0.12.0](#notes-for-0120), [Data quality checks](#data-quality-checks), [Workers for one kind of work, and a limit per user](#workers-for-one-kind-of-work-and-a-limit-per-user), [Use a private package index](../how-to/private-package-index.md), [Queries run in a process of their own](#queries-run-in-a-process-of-their-own), [Queries and deploys cannot get stuck](#queries-and-deploys-cannot-get-stuck), [Control characters in the log](../how-to/deploy-with-compose.md#the-sweep) |
| 0.11.0 | Migrations `0018` and `0019`; set every secret you created again; every worker upgraded first; lock Python projects again; new limits on request bodies and SQL text; workers stop at 4 GB. | [Upgrade to the release with artifacts](../how-to/upgrade-to-artifacts.md) |
| 0.10.0 | A package index URL with a query string is refused; move a `uv.toml` into `pyproject.toml`; lineage and failure causes changed. | This row |
| 0.9.0 | Upgrade every worker before you deploy Python assets; rewrite `asset(deps=...)` as `asset(inputs=...)`; move helper modules out of `assets/`; an older bundle needs three additions. | [Upgrading](../how-to/deploy-with-compose.md#upgrading), [Projects and deploys](../how-to/projects.md) |

## Notes for the next release

### Small files of a table can be merged

A table that is loaded often collects small files, which makes it slow to read from an object store such as S3; on a
local disk it makes little difference. `lakana table compact NAME` merges them, also from the web interface, the SDK and
the REST API; no row changes
([A table with many small files](../how-to/merge-small-files.md)). Nothing is merged unless somebody asks for it. It needs the
rights of `lakana table maintain`. Upgrade every worker first: while one of an older release runs, the command is refused.
A program that lists the event types of the audit log meets a new one, `TABLE_COMPACTED`.

### File rewrites by another engine are compared

Another engine, such as Spark, can write a table's rows into fewer files and commit that as a `replace` snapshot. Table
health and drift now compare what its files state, and count it as a rewrite only if that agrees; otherwise it counts as
a normal write. You need to do nothing
([A compaction by another engine](../reference/table-health.md#a-compaction-by-another-engine)).

### Maintenance leaves unused files alone during every write

`lakana table maintain` removes no unused files while a write, other maintenance or a task of the table runs. Before, only
writes that create, replace or append counted. The next run removes them.

### A NULL list of structs stays NULL

A SQL merge writes a NULL list of structs, or a NULL map with struct values, as NULL and an empty one as empty, also for
the rows that it copies from older data files. Files that are already there are not changed. You need to do nothing.

### Fields inside a nested column can have any name

A SQL merge writes every field inside a struct, list or map, also one with a name such as `my-city` inside a list of
lists or in the key of a map. Every write is refused, with a message that says what helps, when two fields would get the
same name in a data file. A merge or a history write is also refused when it reads a data file that has a field at another
place than the table's schema, and so is a commit with such a data file. Ordinary tables are not affected, and you need
to do nothing ([Filter rows](../how-to/filter-rows.md)).

## Notes for 0.29.0

Before the upgrade, decide whether old query results may be deleted (the first section). Migrations `0113` and `0114` are
quick, but each locks a table for a moment, so run them when no backup or long read of the database is under way.
If you set `LAKANA_LAUNCHER__EGRESS_REFUSED`, check that it is not only blanks or commas. The other sections say what is
new and what you can change.

### Stored results of queries are deleted after 30 days

The rows of a query that a person or a program ran are now deleted 30 days after the query ended. Until now they stayed
for ever and used storage. **This includes results from before the upgrade:** the first worker of this release that
starts begins to delete those that are older. The same holds for table previews and the rows of failed checks. The query stays in the
history and can be run again. Tables, pipeline runs, artifacts and task logs are not touched.

**To keep every result, set `LAKANA_QUERY_RESULTS__KEEP_DAYS` to `forever`, or to a larger number of days, on every
worker, on every machine, before you start the first worker of this release.** One worker without it is enough to delete
them. In the bundle the place is `x-lakana-env` in `compose.yaml`, and `x-shared` in the file of
[a second machine with workers](../how-to/run-workers-on-several-hosts.md). A deleted result cannot be brought back.
`lakana bundle upgrade` asks you before it goes on, unless the setting is there.

Asking for a deleted result answers `410` with the code `result_gone`; the Python SDK raises `lakana.errors.Gone`.
`lakana query list` shows the queries you ran, so you can download what you need before the upgrade
([How long a result is kept](../how-to/download-a-query-result.md#how-long-a-result-is-kept)).

### One command upgrades a Compose bundle

`lakana bundle upgrade` checks a bundle, downloads and verifies the new images, makes a backup, migrates the database and
starts the new release. If something fails before the database changed, it starts the old release again. It can
do the upgrade **to** this release already, from 0.26.0 on: install this release's `lakana` on the bundle's host
and start with `--dry-run`. What it does, and when to upgrade by hand, is in
[Upgrading](../how-to/deploy-with-compose.md#upgrading). The steps you know still work.

Its backup holds the master key. Copy it to another machine and keep it private.

### A query gets half of its worker's memory

`LAKANA_QUERY_LIMITS__MEMORY_LIMIT` is now `auto`: a query may use half of the memory limit of the worker that runs
it. Until now it was `1GB` everywhere. In the bundle, with workers of `4g`, a query gets about 1.8 GB, so large sorts and
joins finish sooner. **A worker whose container has less than about 2.1g now gives a query less than before**: 460 MB with `1g`.
Its large queries then use the disk earlier and take longer, and without a directory for temporary
files they can fail. To keep the old size, set `LAKANA_QUERY_LIMITS__MEMORY_LIMIT` to `1GB`. If you set a size
before, it still applies.

### A query that runs out of memory is tried once more

A query that only reads and runs out of memory, or of disk for temporary files, is now run once more with two processor
threads, which needs less memory for some queries. If that works, you get the result instead of an error. If not, the
error comes later than before, but never after the time limit. Queries that write are not repeated. The query's status
says it in the new field `second_try_threads`
([A query that runs out of memory is tried twice](../how-to/stop-a-query.md#a-query-that-runs-out-of-memory-is-tried-twice)).
You need to do nothing. To turn it off, set `LAKANA_QUERY_LIMITS__THREADS` to `2` on the workers; every query then
uses two threads. Migration `0114` adds one empty column to the queries, which is quick.

The signed addresses through which a query reads its files in object storage are now valid for as long as the query may
run and a little longer, at least 5 minutes, instead of always 5 minutes, so a query that opens a file later than that
no longer fails with `403 Forbidden`.

### Small queries and some joins are faster

Each worker now keeps one query process started and waiting, so a small query answers about a tenth of a second
sooner. Each query still has a process of its own that ends with it. The waiting one takes about 60 MB of the worker's
memory; on Linux it is the first to go when memory is short. You need to do nothing. To turn it off, set
`LAKANA_WORKER__READY_QUERY_PROCESS` to `false` on the workers and restart them.

A join of a large table with a small one in object storage now usually keeps the small one in memory, whichever the query
names first, and then needs far less memory. You need to do nothing.

### Workers on several hosts

[Run workers on several hosts](../how-to/run-workers-on-several-hosts.md) shows how to add a second machine. These
things changed for it:

- The database address takes `?sslmode=verify-full`, and `&sslrootcert=` with the path of a PEM file for a private
  authority. Then every connection to PostgreSQL is encrypted and the database's certificate is checked. Any other
  `sslmode` is refused at the start with a message; before, every `sslmode` ended in an error.
  A `sslmode=` or `sslrootcert=` without a value is refused too.
- When a worker cannot reach the object store, or the store refuses its credentials, the failed query, task or deploy
  says that and names the environment. The text was `Unexpected error: …` or an internal error before. Any other
  answer of the store, such as that it is full, reads as before. The worker's log has the error code and the host.
- A worker whose master key is missing or cannot read the stored secrets says so in its log when it starts.
- A server with `LAKANA_UI__ENABLED=false`, no `LAKANA_UI__PUBLIC_URL` and no `LAKANA_OIDC__ISSUER` no longer turns single
  sign-on off for the instance when it starts. To turn it off, start a server with the web interface and without the
  issuer.
- `LAKANA_LAUNCHER__EGRESS_REFUSED` with only blanks or commas stops the launcher with a message. Empty stays allowed.

If your object store has a certificate of a private authority, set `SSL_CERT_FILE` beside `AWS_CA_BUNDLE`: see
[Object store certificates](../reference/network-settings.md#object-store-certificates-for-queries).

### What each repository and table uses

Lakana now records per day how much worker time, memory, bytes and storage each environment, repository, asset and
table used, and keeps it for 13 months. An administrator reads it with `lakana usage list`: [See what your instance
uses](../how-to/see-what-your-instance-uses.md). No record names a person, and there is nothing to switch on. The
records begin when the new release starts; earlier days are not filled in.

- Migration `0113` makes two new tables and adds two empty columns to the catalog's list of tables, which is quick. It
  locks that list for a moment, so run it when no backup or long read of the catalog is under way.
- In the first hours after the upgrade the hourly sweep reads the metadata file of each managed table once, up to 200
  tables a sweep, to learn the size of its older versions. A table that is written before that needs no reading.
- With `LAKANA_RUN__SWEEP_INTERVAL` at `0` no storage is recorded, and old records are not removed.

### Metrics for a monitoring system

The server can answer Prometheus and similar systems at `/metrics`: waiting work, workers, and what failed in the last
10 minutes, without names. It is off until you set `LAKANA_METRICS__TOKEN`, so an upgrade changes nothing. How to switch
it on, also in a Compose bundle: [Watch Lakana with a monitoring system](../how-to/watch-with-a-monitoring-system.md).

### The server can tell you about a newer release

The server can ask pypi.org once a day whether there is a newer release of Lakana, and tells administrators in
`lakana status` and on Home. It is off until you set `LAKANA_UPDATE_CHECK__ENABLED=true`, so an upgrade changes nothing
and nothing is sent ([What it sends](what-leaves-the-machine.md#the-check-for-a-new-version)). A newly made Compose
bundle has the setting in `.env`. In a bundle you already have, add the line to `.env`, and this one under
`environment:` of the service `server` in `compose.yaml`:

- `LAKANA_UPDATE_CHECK__ENABLED: ${LAKANA_UPDATE_CHECK__ENABLED:-false}`

If the server needs a proxy for it, add `LAKANA_UPDATE_CHECK__PROXY` in the same two places.

[A newer release](../how-to/instance-health.md#a-newer-release) says what you see then.

### The answer to a cancel of somebody else's query

It now holds what the query list shows; its other fields are null.

### Nested columns are checked more strictly

Lakana reads the fields inside a struct, list or map by name. It now looks at what each data file calls them, and refuses
a read, write or commit that it cannot match safely, with a message that says what helps. This can concern a table that
another Iceberg client made, if a field inside a nested column was renamed, moved, or dropped and added again, or has a
character such as a hyphen, a space or a dot in its name. Other tables are not affected, and there is nothing to do before
the upgrade. [Filter rows](../how-to/filter-rows.md) says which names can be read and written, and [the table of
refusals](../reference/checks.md) what each message about a commit asks for.

### Numbers in a table's write properties have limits

When Lakana writes to a table, it follows table properties such as `write.target-file-size-bytes` and the
`write.parquet.*` settings. Numbers outside sensible limits are now treated as the nearest limit or the default. The next write to a
table with such a number uses the limit; files that are already there, the properties themselves and other programs
are not affected. A property that should hold a number and doesn't is refused with an error that names it. You need to do nothing
([Table properties that Lakana's writes follow](../reference/rest-api.md#table-properties-that-lakanas-writes-follow)).

## Notes for 0.28.0

### A server stopped in the middle of a commit is noticed within minutes

A table write sent in parts (`lakana load` of a large file, `tables.begin_upload`) is committed once. When the
server process was killed during that commit, asking again answered for up to a day that the commit still
runs. Now the answer changes to `upload_outcome_unknown` about two minutes after the first time you ask, and
names the table to look at. The Python SDK asks by itself. A commit that still runs keeps answering
`upload_commit_running`, however long it takes. After `upload_outcome_unknown` that commit can no longer
write, so what the table's latest snapshot shows then is final.

Migration `0111` is quick, but it waits for its turn. It adds an empty column to the table of open uploads, which
Postgres does not rewrite. It locks that table for a moment, so a long read of it, or a backup that is running, holds
the migration up, and the uploads that come after wait too. Run it when neither is under way.

Let table writes that are being committed finish before you replace the old server: only a server of the new release
can show that its commit still runs.

### One account uses at most half of the upload and download slots

A server process receives 4 table appends at once (`LAKANA_APPEND__MAX_CONCURRENT`) and sends 32 artifact files.
Now one account, a person or a service account with all its tokens, holds at most half of them, so that its own
requests cannot take all of them. The tasks that run as an account share a half of their own. Artifact files that are
uploaded no longer count with the table appends: they have as many slots again. A history write with
`LAKANA_APPEND__MAX_CONCURRENT_HISTORY` at 2 or more follows the same rule.

A refusal is still `503` with `Retry-After: 1`, and its text says that the slots are your account's own. If one service
account writes more than 2 tables at once through the API, or more than 2 Python tasks that run as one account write at
the same moment, raise `LAKANA_APPEND__MAX_CONCURRENT` to twice that number, with the server's memory.

A file of an artifact that arrives at less than 16 KiB/s in the long run is refused with `408`. A pause of up to
`LAKANA_APPEND__READ_TIMEOUT_SECONDS` is fine.

### Several servers can start together

Two servers that start on one database at the same moment, or two `lakana-server migrate`, wait for each other
instead of one of them ending with an error. A second server on a SQLite file stops and says why. Wrong codes of
`lakana login --device` are counted for all servers together, in the new table of migration `0112`, which is quick.
How to run several servers: [Run several servers](../how-to/run-several-servers.md).

### A damaged manifest is refused

A manifest is the file of Iceberg metadata that lists data files. When its length differs from the one the table's
manifest list states, every query, write and maintenance run of the table refuses it, and nothing is committed or
deleted. Restore the file from a backup of the storage. A commit through the Iceberg REST catalog that brings such a
manifest is refused as well; the common Iceberg clients state the right length.

Lakana refuses a commit whose manifest list states no live files for a manifest that has some. Counts that are left
out are allowed.

### Queries larger than their memory can use the disk

A query that needs more memory than `LAKANA_QUERY_LIMITS__MEMORY_LIMIT` used to fail, except with local file
storage. It can now go on with temporary files on disk, encrypted and removed when the query ends. A newly made
Compose bundle does this by itself. Everywhere else it stays off until you name a directory.

To turn it on in a bundle you already have, use the image of this release and add three things to `compose.yaml`:

- under `environment:` of the service `worker`: `LAKANA_QUERY_LIMITS__TEMP_DIRECTORY: /var/lib/lakana-scratch`
- under `volumes:` of the service `worker`: `- query-scratch:/var/lib/lakana-scratch`
- under the `volumes:` at the end of the file: `query-scratch:`

One query may use 10 GB of disk (`LAKANA_QUERY_LIMITS__MAX_TEMP_DIRECTORY_SIZE`). If you set that yourself, write
a number and a unit, such as `10GB`. A worker now refuses to start with a negative size, `none`, or text after the
unit, which earlier releases passed on to DuckDB. See
[Queries larger than their memory](../how-to/deploy-with-compose.md#queries-larger-than-their-memory) for how much to
plan.

Workers that share the disk share its room evenly: a query gets its limit, or its worker's share when that is
less. With two workers and 12 GB of room, each query may use 6 GB.

### A busy server lets requests take turns

A server now works on 20 API requests at a time (`LAKANA_REQUESTS__MAX_CONCURRENT`). Others wait for their turn, for
10 seconds at most (`LAKANA_REQUESTS__WAIT_SECONDS`); then they are answered `503` with `Retry-After` and the code
`server_busy`. Nothing of such a request was carried out. The SDK and the command line send it again by themselves; a
client of your own can do the same, also for a write. One account has at most half of the 20 at work, so a script that
sends many requests at once may see some of them wait.

Each server opens at most 25 connections to PostgreSQL: 20 and 5 more. This is more than in earlier releases. If you run several
servers or many workers, compare that with `max_connections`:
[Connections to PostgreSQL](../how-to/run-several-servers.md#connections-to-postgresql).

The Compose bundle now lets the server and the workers open 16,384 files each, connections included; newer
releases of Docker give a container 1,024. In a bundle you already have, give the services `server` and `worker`
in `compose.yaml` the key `ulimits` with `nofile: 16384` under it.

Server and workers close their connections to the object store as soon as a request or task is done with them.

### A worker short of memory hands its work back

When a worker reaches its memory limit because it has grown itself, it now restarts, instead of ending a small query or
task that runs beside it. Tasks that ran beside other work, and queries that only read, start again by themselves,
without a failed attempt. A worker that stops for memory again and again waits before it takes work.
A worker that needs more than its limit before it does any work now refuses to start and says so. If you set
`LAKANA_WORKER__MEMORY_LIMIT` or `LAKANA_WORKER_MEMORY` below 512 MB, raise it before you upgrade.

## Notes for 0.27.0

### AI agents can work with Lakana

The command line has a new command, `lakana mcp serve`, which offers Lakana's catalog, queries and runs to
an AI agent. It comes with the extra `mcp` of the package `lakana`. Nothing starts by itself.
Without the option `--allow` an agent changes no data; with it, it can also start runs and deploy. It
never sees or does more than the account it signs in with may:
[Let an AI agent work with Lakana](../how-to/connect-an-ai-agent.md).

### The audit log names the personal access token

Each audit event now also holds the key id of the personal access token its principal was signed in with
(`token_key_id`), never the secret. `lakana audit list`, the REST API, the Python SDK and Settings › Audit
log show it, and the first three can list the events of one token (`--token-key-id`,
[which token acted](../how-to/export-and-keep-the-audit-log.md#which-token-acted)). Who may
read the log does not change.

- **Events written before the upgrade stay empty.** Nothing is filled in afterwards.
- **The migration is quick, but it waits for its turn.** It adds an empty column to the tables of queries,
  deploys, runs and audit events. Postgres does not rewrite them, whatever their size. It locks each table
  for that moment, so a long read of the audit log, or a backup that is running, holds the migration up,
  and what comes after waits too. Run it when neither is under way.
- **Upgrade the server and the workers together**, as always. An older worker writes its events without the
  token.
- **A read that is recorded once an hour is now recorded once an hour for each token**: other people's
  activity, a table's file, an artifact's download. Expect a few more events from people who use several.
- **Going back** to an older release with a downgrade of the database removes the column and what it held.

## Notes for 0.26.1

### New Parquet files use version 2 data pages

Lakana now needs pyarrow 27 or later, in the Python SDK too. pyarrow 27 writes Parquet files with version 2
data pages, where earlier versions wrote version 1. This applies to the data files of tables and to query
results saved as Parquet. Existing files stay as they are, and a table may hold files of both kinds.

DuckDB, Polars and pyarrow read both. If another program reads the tables through the Iceberg REST catalog, or
opens downloaded Parquet files, check that it reads version 2 data pages before you upgrade.

### Some JSON files are no longer read

pyarrow 27 reads JSON more strictly. `lakana load` refuses a newline-delimited JSON file, and creating an
external table refuses its first matching JSON file, when a line

- is longer than 1,000,000 bytes, or
- holds `NaN`, `Infinity`, `-Infinity` or a whole number below -2^63 or of 2^64 or more. Python's
  `json.dumps` writes the first three unless you pass `allow_nan=False`.

Write `null` for a value that is no number, a very large number as text, and load very long lines from a
Python asset. The message names these limits. External tables that exist already keep working.

## Notes for 0.26.0

### What to do, in order

These notes are for an instance on 0.25.0. From an older release, upgrade to 0.25.0 first; that changes
the database, so make a backup before it too. The sections below follow the order of these steps.

**Before the upgrade, while 0.25.0 runs:**

1. List what would stop the upgrade, and do what each entry says:
   [The upgrade stops while old forms are left](#the-upgrade-stops-while-old-forms-are-left-breaking).
2. See whether a person or an automatic job loses a right it uses:
   [Some changes now need an administrator](#some-changes-now-need-an-administrator-breaking).
3. Correct SQL that puts a clause on a `VALUES` list, and deploy it. Deployed assets, checks, views and saved
   queries with that form fail from the upgrade on, without a new deploy:
   [A `VALUES` list](#a-values-list-takes-only-order-by-limit-and-offset-breaking).
4. Prepare what reads Lakana's answers. A script or a program that reads a list, a value or an exit code
   that changes stops working at the moment of the upgrade, so have its new version ready:

    | You have | Read |
    |---|---|
    | A script that runs `lakana` | [The command line](#one-shape-for-the-command-line-breaking), [the exit codes](#one-error-body-final-statuses-and-exit-codes-breaking), [the values](#one-spelling-for-every-value-breaking) |
    | A program or a Python asset that uses the SDK | [The SDK](#one-way-to-page-and-one-order-of-arguments-in-the-python-sdk-breaking), [its exceptions](#one-error-body-final-statuses-and-exit-codes-breaking), [the values](#one-spelling-for-every-value-breaking) |
    | A program that calls the REST API | [The errors and statuses](#one-error-body-final-statuses-and-exit-codes-breaking), [the lists](#every-list-has-one-shape-and-one-paging-breaking), [the values](#one-spelling-for-every-value-breaking) |
    | A receiver of a job's notifications in the `json` format | [The fields](#the-json-message-of-a-job-has-new-field-names-breaking), [the values](#one-spelling-for-every-value-breaking) |
    | A filter on the worker's log | [The loggers](#task-messages-have-their-own-loggers) |
    | An Iceberg client that writes `lakana.*` entries into a snapshot's summary | [The stored names](#one-list-of-the-names-lakana-stores) |

5. Let runs finish, and [back up](../how-to/deploy-with-compose.md#backups).

**The upgrade:**

1. Rename the settings, and replace a bundle's `compose.yaml` first:
   [One name for each setting](#one-name-for-each-setting-breaking).
2. Decide whether the web interface is on:
   [The web interface is on by default](#the-web-interface-is-on-by-default-breaking).
3. Migrate, then start the server and every worker of the new release, as at
   [every upgrade](#what-every-upgrade-asks). Migration `0108` changes values only, in batches but in one
   transaction, so it takes longer the more runs the instance has. Migration `0109` adds two columns that
   may be empty to the query runs and to the task attempts; it changes no row, so it is quick on a large
   instance too.
4. Upgrade the command line and the SDK together with the server. Version 0.25 of them is refused with a
   400, `client_older_than_server`, whose message names the version to install. Version 0.24 and older do
   not tell the server their version, so they get the new answers and fail with a Python error, such as
   `TypeError: string indices must be integers, not 'str'`.

**After the upgrade:**

1. Change the files of each project that use what a deploy refuses now, also of a project with only SQL
   assets: [The format of `lakana.yaml`](#the-format-of-lakanayaml-has-a-version-breaking).
2. Then lock each project with Python assets to the new `lakana` and deploy it, as after
   [every minor release](#what-every-minor-release-asks-of-projects-with-python-assets). Do this only
   once the server is upgraded.
3. Put the new versions of your scripts and programs in place (step 4 before the upgrade).

Every section that neither these steps nor the table name asks nothing of you.

**Going back.** An upgrade that stopped needs no restore
([If the upgrade stopped](#the-upgrade-stops-while-old-forms-are-left-breaking)). Once migration `0108`
ran, going back needs the backup, as always. The downgrade of the migration writes `api` for the runs of
service accounts and `manual` for those of people.

### The upgrade stops while old forms are left (breaking)

Before migration `0108` runs, Lakana looks for what this release no longer reads. It changes nothing
while something is found: `lakana-server migrate` prints what it found, each with what to do, and ends
with exit code 1. In the Compose bundle no server or worker of the new release then starts (`docker
compose logs migrate` shows the list); a local instance does not start, prints it, and `lakana server
start --local` exits with 11.

**Look before you upgrade**, while 0.25.0 is running. This reads the database with the new image and
changes nothing; exit code 0 means that nothing stops the upgrade:

<!-- not tested: needs a running bundle of the previous release and the new image; test_main.py covers the command -->
```bash
LAKANA_IMAGE=ghcr.io/lakana-labs/lakana:<new version> docker compose run --rm --no-deps migrate lakana-server check-upgrade
```

Elsewhere, run `lakana-server check-upgrade` of the new release with `LAKANA_DATABASE__URL` set to the
database. Do what each entry says, with 0.25.0 and its `lakana`. **Follow the steps of an entry in their
order:** a step that removes something comes last, and only when the one before it has succeeded.

| What stops the upgrade | Did 0.25.0 warn? | What to do |
|---|---|---|
| A namespace, table or view whose name holds a dot in one part | yes, at the server's start and on Home | the printed `lakana table rename --parts` or `lakana ns rename --parts` |
| A name with `%`, a hidden or look-alike character, an outer space, or any other character a new name may not have | no | the same |
| Any name with nothing between two dots, or before or after one (`a..b`, `.a`) | yes | no command of 0.25.0 reaches it: make a backup, stop the server and the workers, and run the printed SQL script, as below |
| An artifact or model whose name holds a dot, a hidden character or an outer space | the dot only | store it under a new name first, then drop the old one: with `lakana artifact drop`, or for a dot with the printed REST request. Below a namespace that must be renamed: rename that first and check again |
| A deleted environment that can still be restored and holds such a name | no | `lakana env restore` and rename, or wait until its undo period has passed. A restored one is open again to everyone who had access |
| A row filter or column mask marked `pending` | in the lists only | no command: the worker of 0.25.0 moves it over at its next sweep |
| Any other row filter or column mask that follows a column's name instead of the column (`bound` is `no`) | in the lists only | create it again first; revoke the old one only when that has succeeded. While its table or a namespace above it must be renamed, the list has no command for it: rename first and check again |
| A project deployed before 0.21.0 whose current version does not say how its tables are written | no | deploy it again; if its repository is gone, `lakana undeploy`, which keeps its tables and history |

**The new names.** Each name in the list is free, and none is proposed twice: where the simplest one is
taken by a namespace, a table, a dropped table, a project or somebody's right, it has a number at its end.
If you choose another, take one that no table or namespace has and nobody has a right on: a right on a
namespace holds for everything that is ever below its path.

**The SQL script** is one transaction. Run it like this:

1. Make a backup, and stop the server and every worker, so that nobody deploys a project with one of the
   new names in between. In the Compose bundle:
   `docker compose stop server worker worker-interactive worker-pipeline`.
2. Run `check-upgrade` once more, as above, and save the lines from `BEGIN;` to `COMMIT;` that it prints
   now in a file. Do not copy them from a log or from the output of a local start, which put a prefix
   before each line.
3. Run the file with a shell that stops at the first error:

    | Where the database is | Command |
    |---|---|
    | The Compose bundle | `docker compose exec -T postgres psql -U lakana -d lakana -v ON_ERROR_STOP=1 < FILE` |
    | Another Postgres | `psql -v ON_ERROR_STOP=1 -f FILE`, with your connection |
    | A local instance | `sqlite3 -bail lakana.db < FILE`, in its data directory |

4. Start 0.25.0 again and do what else the list says.

It checks again that each new name is free. An error about a missing (NULL) name means that one is taken by
now; nothing has changed then, so check again. Rights, row filters and column masks stay with their tables,
and a table dropped below a renamed namespace can still be restored, under the new name.

A table that a project builds is renamed in git, not by the command: take its file out of the project
and deploy, rename the table, put the file back under the new name and deploy. The table keeps its
grants, row filters, column masks and history. Then change the queries, views and project files that
named the old name, and the access files before you apply them again.

**If the upgrade stopped**, nothing in the database has changed. Put the old `compose.yaml` and `.env`
back, start 0.25.0 with `docker compose up -d --wait`, do what each entry says, and upgrade again. No
restore is needed.

**What does not stop the upgrade, and is refused later:**

- A dropped table with such a name comes back only under a new one: `lakana table undrop … --as …`.
- A row filter or column mask from before 0.22.0 that comes back with a restored table refuses every read
  of the people it applies to, until it is created again and the old one is revoked.
- An older version of a project, deployed before 0.21.0, stays readable; a rollback to it, and a run that
  still waits with it, fails before it writes.

**Removed with it:** `--parts` of `lakana ns rename` and `lakana table rename`; a list of parts as the
name in `client.namespaces.rename` and `client.tables.rename` of the Python SDK, which now take the
dotted name alone; the row **Rename needed** on Home, which is the kind `legacy_name` and the field
`command` of `GET /api/v1/home/attention`. A row filter or column mask on an Iceberg table is never
applied by name.

### Some changes now need an administrator (breaking)

These answer `403` for someone who holds the action but not the `ADMIN` role on the instance:

| Change | Code |
|---|---|
| Revoke a row filter or column mask that applies to you, directly or through a group | `policy_applies_to_you` |
| Drop or rebuild a table, or delete an environment, with a row filter or column mask that applies to you | `policy_applies_to_you` |
| Set or shorten the retention of a table with a row filter or column mask that applies to you, or of an environment that holds one without a retention of its own | `policy_applies_to_you` |
| End the protection of an environment while a retention there would let go of a table with a row filter or column mask that applies to you | `policy_applies_to_you` |
| Create a row filter or column mask for yourself, or a group of yours, that reads a column masked for you | `policy_reads_masked_column` |
| Deactivate an administrator | `admin_deactivation_needs_admin` |
| Let runs write as a service account that is an administrator (`lakana deployment set-run-as`) | `admin_binding_needs_admin` |
| Change the URL, default ref or known hosts of a repository whose runs write as such an account (`lakana repo update`) | `admin_binding_needs_admin` |

**Check before you upgrade.** `lakana row-filter list` and `lakana column-mask list` show who each
policy is for; both take `--principal` or `--group`.

- **A clean-up job that drops tables or environments, or sets retentions.** It fails where a row filter or column mask
  applies to its service account, also through a group of everyone. Make the policy for a group
  without that account, or take the account out of the group.
- **Owners who drop or rebuild their own tables.** Someone a policy on the table names asks an
  administrator to do it, or to revoke the policy first.
- **Retentions.** The same people ask an administrator to set or shorten one. They still make it longer
  or remove it themselves, and a retention set before the upgrade stays. Before they end an
  environment's protection they turn off the retentions that apply to such a table, or ask an
  administrator.
- **Policy managers.** One who is masked cannot correct their own mask; an administrator creates the new
  one and revokes the old one.
- **Automation with an administrator's task or CI token.** Such a token never counts as an
  administrator; use a personal token.

[What only an administrator may
do](../reference/access.md#what-only-an-administrator-may-do-whatever-else-you-hold) lists every case.
A binding made before the upgrade stays.
To find such bindings, compare the accounts that `lakana deployment --env ENV` shows (before the
upgrade: `lakana deployments --env ENV`) with the holders of `ADMIN`: `lakana grant list --role ADMIN
--kind INSTANCE`, and `lakana group members GROUP` for each group in that list.

**A column mask waits for a policy that reads its column.** Creating a mask, on its own or in an
access file, answers `409` (`mask_read_by_policy`) while a row filter or column mask that someone it is
for made for themselves reads the column. The message names that policy. If it is still needed, an
administrator creates the same one again, revokes the old one, and then creates the mask. Where an
access file manages the environment, make that replacement with `--override-managed --reason`, then apply
the file with the mask. If the policy is not needed any more, revoke it and create the mask; with an
access file that takes two applies, first a file without the policy, then one with the mask ([the
rule](../reference/access.md#what-only-an-administrator-may-do-whatever-else-you-hold)).

**A task token needs an environment that exists.** `lakana task-token mint` (`POST
/api/v1/task-tokens`) answers `404` for a name no environment has, and for an environment in which the
caller holds nothing.

**One administrator always remains** on SQLite too when two changes are made at the same moment.

### A `VALUES` list takes only `ORDER BY`, `LIMIT` and `OFFSET` (breaking)

A query that puts another clause or an alias on a `VALUES` list inside a `WITH`, a set operation or
parentheses is refused, as it already was where the list stands alone. An example is
`WITH c AS (VALUES (1), (2) WHERE TRUE) SELECT * FROM c`.

Search the SQL of your projects for `VALUES`, assets, views and checks alike, and your saved queries.
Correct what you find while 0.25.0 still runs, and deploy it. `lakana-server check-upgrade` does not
find it, and Lakana reads the SQL at every run and every read, so what is deployed already breaks
without a new deploy:

| What holds the form | After the upgrade |
|---|---|
| An SQL asset or a check | Its next run fails with `query_invalid` |
| A view | The next query that reads it is refused |
| A saved query | It is refused the next time someone runs it |

Put the list into a `SELECT`, which runs on 0.25.0 too:
`WITH c AS (SELECT * FROM (VALUES (1), (2)) AS t(col0) WHERE TRUE) SELECT * FROM c`.

Keep the names of the columns. A list without names calls them `col0`, `col1` and so on, so write
those: another name, as in `AS t(a)`, renames the column of the table the asset builds, and the
write is refused until the asset allows it with `evolve_schema: true`.

DuckDB itself refuses most of these forms; where one ran until now, Lakana had made another query of it.
A `JOIN` in the same parentheses as the list is one that DuckDB runs, and 0.25.0 refused it already.

### One name for each setting (breaking)

The server, the workers and their health check, the launcher, the egress proxy, a local instance and
Docker Compose stop at an old name and name the new one; none runs with a default instead. The
message never shows a value. An old name also stops the start when its value is empty, and when the new
name is set too. `lakana server start --local` then exits with 3.

| Old name | New name |
|---|---|
| `LAKANA_AUTH_AUDIT__PER_IP_PER_MINUTE` | `LAKANA_AUDIT__SIGN_IN_FAILURES_PER_IP_PER_MINUTE` |
| `LAKANA_DENIAL_AUDIT__PER_PRINCIPAL_PER_MINUTE` | `LAKANA_AUDIT__DENIALS_PER_PRINCIPAL_PER_MINUTE` |
| `LAKANA_VIEW_AUDIT__ENABLED` | `LAKANA_AUDIT__VIEWS_ENABLED` |
| `LAKANA_VIEW_AUDIT__WINDOW_MINUTES` | `LAKANA_AUDIT__VIEW_WINDOW_MINUTES` |
| `LAKANA_BOOTSTRAP_ADMIN` | `LAKANA_BOOTSTRAP__ADMIN` |
| `LAKANA_BOOTSTRAP_PAT_KEY_ID` | `LAKANA_BOOTSTRAP__PAT_KEY_ID` |
| `LAKANA_BOOTSTRAP_PAT_SECRET` | `LAKANA_BOOTSTRAP__PAT_SECRET` |
| `LAKANA_BOOTSTRAP_TOKEN_FILE` | `LAKANA_BOOTSTRAP__TOKEN_FILE` |

Each `_AUDIT` group could also be set as one JSON value, in `LAKANA_AUTH_AUDIT`, `LAKANA_DENIAL_AUDIT` or
`LAKANA_VIEW_AUDIT`. These names stop the start too: write each value on its own, under the new name.

In the `.env` of a Compose bundle also:

| Old name | New name |
|---|---|
| `LAKANA_BIND` | `LAKANA_PUBLISHED_ADDRESS` |
| `LAKANA_PORT` | `LAKANA_PUBLISHED_PORT` |
| `LAKANA_RUNNER` | `LAKANA_RUN__RUNNER` |
| `LAKANA_INGESTION_ROOTS` | `LAKANA_LAUNCHER__INGESTION_ROOTS` |
| `LAKANA_EGRESS_REFUSED` | `LAKANA_LAUNCHER__EGRESS_REFUSED` |
| `LAKANA_EGRESS_UPSTREAM_PROXY` | `LAKANA_EGRESS__UPSTREAM_PROXY` |

Every value keeps its meaning. For a bundle, change both files before you start the new image, in this
order, and do not run `docker compose` between the two edits:

1. Keep copies of `compose.yaml` and `.env`; they are the way back.
2. Replace `compose.yaml` ([Upgrading](../how-to/deploy-with-compose.md#upgrading)). The new one refuses an
   `.env` that lacks the published address or port or still has an old name, so it never publishes
   elsewhere than before.
3. Rename the lines in `.env`. `lakana bundle plan DIRECTORY`, with the new command line, lists each. It
   writes nothing, and says so when `compose.yaml` is still the old one.

**With an old `compose.yaml` and the new image the database is upgraded before the server refuses the old
names.** Going back then needs the backup. With an old `compose.yaml` and a renamed `.env` the published
address and port are empty, so the server is not published where you chose. Do not start either.

Outside a bundle, rename the settings wherever you set them.

The server and the workers now accept the same `LAKANA_TABLES__` settings; set them alike on both.

### The web interface is on by default (breaking)

`LAKANA_UI__ENABLED` is `true` when it is not set. An instance that never set it, or
`LAKANA_UI__PUBLIC_URL`, now answers a browser at `http://localhost:<port>` on its own machine only,
and says so in its log at start; the REST API answers everywhere as before. To serve the interface to other
machines set `LAKANA_UI__PUBLIC_URL` to its https address. To keep it off set
`LAKANA_UI__ENABLED=false`. A bundle made by 0.25.0 without `--ui` has that line in its `.env` already,
so its interface stays off until you change it. For a new bundle pass `--no-ui` to `lakana bundle init`,
which otherwise refuses a `--public-url` with `http://` (exit code 2). A server without a built
interface, such as one installed from source, stops at its start and says so: build it or turn the
interface off.

### The format of `lakana.yaml` has a version (breaking)

- `version: 1` may stand in `lakana.yaml`; a missing `version` means 1. Any other value is refused
  before the rest of the file is read. `lakana init` writes the line.
- `properties:` is refused: Lakana stored it and never read it. Remove it. Deployed versions that have it
  keep running.
- `materialize: incremental` and `incremental_key` are refused, in `lakana.yaml` and in an asset's front
  matter. `materialize` says what an asset is, a `table` or a `view`; `write` says how a run changes a
  table:

  | Before | Now |
  |---|---|
  | `materialize: incremental` | `write: append` |
  | `incremental_key: ordered_at` | `watermark: ordered_at` |

  The runs are the same. A deployed project keeps running as it was deployed, so change its files before
  its next deploy. 0.25.0 already understands `write: append` and `watermark`, so you can also make that
  change before the upgrade. The project version page shows `table` for such an asset.

### One shape for the command line (breaking)

**The JSON of a list is an object.** With `--output json` every list prints
`{"items": [...], "next_cursor": ...}`, the shape the REST API and the SDK have. Most lists printed a
bare array before, so a script that reads one must be changed when you upgrade the command line;
there is no old spelling for it. With `jq`, after `lakana --output json runs list |`:

| Before | Now |
|---|---|
| `jq -r '.[].id'` | `jq -r '.items[].id'` |
| `jq '.[0]'` | `jq '.items[0]'` |

`length` becomes `.items | length`. In a script that must work with both versions, start the filter
with `(.items? // .)`. `next_cursor` is `null` on the last page; otherwise pass it to `--cursor`.
These lists were objects already, and a field has another name:

| Command | Before | Now |
|---|---|---|
| `lakana artifact versions list` | `artifact`, `versions` | `lakana artifact version list`: `items`, `next_cursor`, `artifact` |
| `lakana orphans` | `orphans`, `hidden`, `next_cursor` | `items`, `next_cursor`, `hidden` |
| `lakana runs failed` | `items`, `truncated` | `items`, `next_cursor` |
| `lakana search` | `results`, `limit`, `offset`, `has_more` | `items`, `next_cursor` |
| `lakana search --by-kind` | `kinds` | `items`, `next_cursor` |
| `lakana task history` | `attempts`, `next_cursor` | `items`, `next_cursor` |

`lakana audit list --all` and `lakana artifact open-upload list --all` print the same object as
without `--all`, with `next_cursor` `null`. The rows of a query stay an array of objects, because
they are your data: `lakana sql`, `lakana query result` and `lakana check rows` are unchanged.

A command that changes something and gets nothing back prints `{"status": "ok"}`, without the
`message` it had before. `lakana init`, `lakana bundle init`, `lakana server stop`, `lakana server
reset` and `lakana access export --output-file` print it too, where they printed a sentence.

`--limit` takes up to 1,000 on every paged list, and `lakana table list` and `lakana runs failed` show 100
rows by default, no longer 50. `lakana runs failed`, `lakana check list` and `lakana search` take `--cursor`; the line "More
results" of the search now names it instead of `--offset`, which still works. In the SDK,
`client.search` takes `cursor`, and `SearchPage` has `next_cursor`.

These print one JSON document now, where they printed something else with `--output json`:

| Command | Before | Now |
|---|---|---|
| `lakana connection test --all` | an object with one key per connection | `items`, `next_cursor`; each item has the connection's `name` beside the fields of the test |
| `lakana connection test --all --no-wait` | an array of objects with `connection` | `items`, `next_cursor`; each item has `name` too |
| `lakana runs logs`, also with `--follow` | the text of the logs | `items`, `next_cursor`, printed at the end, also after Ctrl-C or an error; each item has `asset` and `text` |
| `lakana access export` | the text of the file | an object with `text` |
| `lakana server start --local` | the logs of the server and the worker around `status` and `message` | `status` and `url`; the logs go to stderr |

The `url` in the JSON of `lakana login`, `lakana profile list` and `lakana --version` no longer has a
user name, password, path parameters (`;...`) or query; the profile file keeps the URL as you gave it.
For an address that cannot be shown safely, such as one with an `@` in its path, `url` is a sentence
that says so instead of a URL.
A server address with a query or a fragment (`?...`, `#...`) is refused by the SDK, `lakana login` and
`lakana bundle init`; end it before the `?` or `#`. This is new for an address with only a `#...`, which worked before.
`lakana profile list` and `delete` still take one.
A CI job cannot sign in (`LAKANA_OIDC`, `Client.from_ci_oidc`) at an address with a user or password in
it, which never worked; with an `http_client` of your own, name the audience as well. An address with
an `@` in its path needs a named audience too (`LAKANA_OIDC_AUDIENCE`).

**New names.** The old names below work until 1.0.0. Each prints one line on stderr that names the
new one, and does exactly what the new one does; an old option together with its new one is refused.
Help, the reference and every message show the new names only.

| Old command | New command |
|---|---|
| `lakana env get` | `lakana env show` |
| `lakana ns get` | `lakana ns show` |
| `lakana principal get` | `lakana principal show` |
| `lakana table get` | `lakana table show` |
| `lakana term get` | `lakana term show` |
| `lakana index add` | `lakana index create` |
| `lakana repo add` | `lakana repo create` |
| `lakana artifact drop` | `lakana artifact delete` |
| `lakana index remove` | `lakana index delete` |
| `lakana passkey remove` | `lakana passkey delete` |
| `lakana profile remove` | `lakana profile delete` |
| `lakana repo remove` | `lakana repo delete` |
| `lakana raw ls` | `lakana raw list` |
| `lakana me set` | `lakana me update` |
| `lakana stored-credential rotated` | `lakana stored-credential mark-rotated` |
| `lakana deployments …` | `lakana deployment …` |
| `lakana artifact versions …` | `lakana artifact version …` |
| `lakana artifact uploads …` | `lakana artifact open-upload …` |

`lakana artifact upload` still uploads: the uploads that were begun and not finished are
`lakana artifact open-upload`.

| Old option | New option |
|---|---|
| `lakana access export -o` | `lakana access export --output-file` |
| `lakana check rows --out` | `lakana check rows --output-file` |
| `lakana grant create --ns` | `lakana grant create --namespace` |
| `lakana grant list --ns` | `lakana grant list --namespace` |
| `lakana query list --all` | `lakana query list --ended` |
| `lakana query result --out` | `lakana query result --output-file` |
| `lakana repo deploy-key --environment` | `lakana repo deploy-key --env` |
| `lakana secret bind --repository` | `lakana secret bind --repo` |
| `lakana secret create --repository` | `lakana secret create --repo` |
| `lakana sql --out` | `lakana sql --output-file` |
| `lakana term list --repository` | `lakana term list --repo` |
| `lakana token list --all` | `lakana token list --every-owner` |

`--all` now means "every item" wherever it stays: `lakana audit list`,
`lakana artifact open-upload list` and `lakana connection test`.

### One way to page and one order of arguments in the Python SDK (breaking)

This changes programs that use the Python SDK, asset code that calls it included.
On the command line it changes one thing: an empty
`--env ""` on a list that spans environments is refused instead of showing every environment.
The old names are gone, not deprecated: a call by an old name raises `AttributeError`.

**What fails loudly.** An old name, an old argument by position that is now by keyword, and
`tokens.list("ana")` raise `AttributeError` or `TypeError` where the call stands. So does every
`task_tokens.mint` with the principal by position: it never mints for the wrong one. A type checker
such as `ty` or `mypy` finds them all before you run the program.

**What does not fail, or fails somewhere else.** Search your code for these:

- **A `list` that returned everything now returns one page** of up to 100 items: `ci_trust_rules`,
  `column_masks`, `configuration`, `deployments`, `environments`, `groups.list_members`, `invites`,
  `jobs`, `package_indexes`, `passkeys`, `recovery_links`, `repositories`, `row_filters`, `secrets`,
  `sessions`, `stored_credentials`, `tables.list`, `tables.list_dropped`, `tokens` and `workers`.
  `for x in client.secrets.list("prod")` still runs and stops after 100. Write `iter` in place of
  `list` wherever you want every item.
- **`None` now means "no filter" in places that refused it.** A variable that is not set then widens
  the answer instead of stopping the program. An empty text raises `ValidationError` in all of them.
  - **`tokens.list(principal=None)` gives an administrator the live tokens of everybody.** A script
    that revokes each token of `client.tokens.list(principal=os.environ.get("LEAVER"))` used to stop
    when `LEAVER` was not set, and **now revokes other people's tokens**. Use `os.environ["LEAVER"]`,
    which raises `KeyError`. `tokens.iter` does the same.
  - **`tables.list_dropped("dev", namespace=None)` gives the dropped tables of every namespace**, no
    longer an error; `tables.iter_dropped` does the same.
  - **`environment=None` means every environment you may read** on the `list` and `iter` of
    `connections`, `deploys`, `queries` and `runs`, as it already did for `saved_queries`.
    `client.runs.list(os.environ.get("LAKANA_ENV"))` used to fail with a variable that is not set;
    use `os.environ["LAKANA_ENV"]`.
- **A list is a `Page`, no longer a Python `list`.** Looping, `len(page)`, `x in page` and unpacking work.
  `page[0]`, slicing and `page + [...]` raise `TypeError`: use `page.items`. **`page == [...]` is
  always `False`**: compare `page.items`. An empty page is still false in an `if`.
- **Two texts that changed places** cannot raise a `TypeError`. `queries.get`, `queries.cancel` and
  `repositories.test_access` with the old order ask for an environment named like the id or the
  repository, and raise `NotFound`; `queries.get` sends nothing itself, so the error comes from the
  first use of its result. `client.sql` and `queries.submit` raise `ValidationError` before anything
  is sent when the first text has whitespace in it and the second has none, as in
  `client.sql("SELECT 1", "dev")`. Any other pair goes to the server, which answers `NotFound` for
  an environment it does not have: SQL without whitespace, such as `FROM"gold.sales"`, is then part
  of the request's URL, and so is SQL whose environment has a space in its name. A call in the old
  order that names `environment=` raises `TypeError`.
- **Without `limit`, `checks.list` and `saved_queries.list` answer 100 items**, no longer 50.

| Before (0.25) | Now |
|---|---|
| `client.sql(sql, environment, timeout)` | `client.sql(environment, sql, *, timeout=)` |
| `queries.submit(sql, environment, ...)` | `queries.submit(environment, sql, ...)` |
| `queries.get(query_id, environment)`, `queries.cancel(query_id, environment)` | `queries.get(environment, query_id)`, `queries.cancel(environment, query_id)` |
| `checks.rows(run_id, check, environment=)` | `checks.rows(environment, run_id, check)` |
| `task_tokens.mint(principal, environment, asset_scope, ttl_seconds)` | `task_tokens.mint(environment, *, principal=, asset_scope=, ttl_seconds=)` |
| `repositories.test_access(name, environment)` | `repositories.test_access(environment, name)` |
| `ci_trust_rules.explain(claims, environment=, repository=)` | `ci_trust_rules.explain(environment, claims, repository=)` |
| `connections.list_all()`, `.iter_all()` | `connections.list()`, `.iter()` |
| `deploys.list_all()`, `.iter_all()`, `.list_page(environment)` | `deploys.list()`, `.iter()`, `.list(environment)` |
| `queries.list_all()`, `.iter_all()`, `.list_page(environment)` | `queries.list()`, `.iter()`, `.list(environment)` |
| `runs.list_all()`, `.iter_all()`, `.list_page(environment)` | `runs.list()`, `.iter()`, `.list(environment)` |
| `list_all(environment="dev")`, `iter_all(environment="dev")` of these four | `list("dev")`, `iter("dev")` |
| `list_page(...)` of `artifacts`, `column_masks`, `grants`, `groups`, `namespaces`, `principals`, `row_filters`, `task_tokens` | `list(...)` of the same resource, with the same filters |
| `tokens.list(principal)` | `tokens.iter(principal=principal)` for all, `tokens.list(principal=principal)` for a page |
| `tokens.list_all()`, `.list_all_page()`, `.iter_all()` | `tokens.list()`, `.list()`, `.iter()` |
| `owner=` of those three (one person's live tokens) | gone; `tokens.iter(principal=)` also has the expired and revoked ones |
| `tables.list_dropped(environment, namespace)` | `tables.iter_dropped(environment, namespace=)` for all, `tables.list_dropped(environment, namespace=)` for a page |
| `tables.list_dropped_page(environment)` | `tables.list_dropped(environment)` |
| `tables.expiring_page(environment)` | `tables.expiring(environment)` |
| `runs.failed().truncated` | `runs.failed().next_cursor is not None`; `runs.iter_failed()` for all |
| `orphans.list(environment).orphans` | `orphans.list(environment).items` |
| `catalog.iter(limit=)` | `catalog.iter(page_size=)` |
| `artifacts.list(environment, namespace)`, `.iter(...)` | `artifacts.list(environment, namespace=)`, `.iter(...)` |
| `artifacts.list_uploads(environment, name)`, `.iter_uploads(...)` | `artifacts.list_uploads(environment, qualified_name=)`, `.iter_uploads(...)` |
| `artifacts.version(environment, name, version)` | `artifacts.version(environment, name, version=)` |
| `raw.list(environment, path)`, `.iter(...)` | `raw.list(environment, path=)`, `.iter(...)` |
| `access.export(scopes)` | `access.export(scopes=)` |
| `environments.update_storage(name, options, secret_ref)` | `environments.update_storage(name, options=, secret_ref=)` |
| `invites.create(name, display_name)` | `invites.create(name, display_name=)` |
| `namespaces.create(environment, namespace, properties)` | `namespaces.create(environment, namespace, properties=)` |
| `runs.log(environment, run_id, asset, offset)` | `runs.log(environment, run_id, asset, offset=)` |
| `runs.wait(environment, run_id, timeout, ...)`, `deploys.wait(environment, deploy_id, timeout, ...)`, `QueryRun.wait(timeout, ...)` | the same with `timeout=`, `poll_interval=`, `max_interval=`, `on_update=` |
| `secrets.bind(environment, name, kind, target)` | `secrets.bind(environment, name, kind, target=)` |
| `secrets.create(environment, name, values, kind, target)` | `secrets.create(environment, name, values, kind=, target=)` |
| `sign_in_settings.update(idle, absolute, window)` | `sign_in_settings.update(idle_timeout_minutes=, absolute_lifetime_minutes=, token_provider_window_days=)` |
| `tables.describe(environment, name, description)` | `tables.describe(environment, name, description=)` |
| a page class of one list, such as `RunPage`, `GrantPage`, `ModelPage`, and `FailedRuns` | `lakana.types.Page`; `AbTestRunPage`, `CheckResultPage`, `ModelComparisonPage`, `RawPage`, `TableListPage` and `OrphanPage` (was `Orphans`) stay, each a `Page` with one field more |
| `from lakana._models import Run` | `from lakana.types import Run` |
| `lakana.resources.runs.run_from_json` and the other helpers that build a class from JSON | internal, with a leading `_` |

**New.**

- **`iter` beside every `list`:** those named above that had none, and `runs.iter_failed`,
  `runs.iter_task_history` and `groups.iter_members`.
- **`lakana.types`** exports every class a method returns or takes, for annotations and
  `isinstance`. It is the promised place to import them from.
- **`lakana.ingest`:** its errors, now with `DirectoryError`, and `files.SOURCE_MODIFIED` and
  `files.DEFAULT_MAX_BYTES` are part of [the stability promise](../reference/stability.md#python-sdk).

### One error body, final statuses and exit codes (breaking)

A program that calls the REST API, catches the SDK's exceptions or reads the command line's exit codes
may need a change. A script that only tells zero from non-zero keeps working.

**The body of an error (REST).** Every error answer of the platform API is
`{"detail", "code"}`, with `field`, `reason`, `state` or `problems` where they apply.

- `type`, the name of a Python class, is removed. Compare `code` instead:

  | Old `type` | `code` |
  |---|---|
  | `NotFoundError` | `not_found` or a more precise one |
  | `AlreadyExistsError` | `already_exists` |
  | `ConflictError` | `conflict` or a more precise one |
  | `ValidationError` | `invalid` or a more precise one |
  | `PermissionDenied` | `permission_denied` or a more precise one |
  | `AuthenticationError` | `not_authenticated` |
  | `SessionEndedError` | `session_ended` |
  | `StepUpRequired` | `step_up_required` |
  | `PasskeyRequired` | `passkey_required` |
  | `NoPasskeyError` | `no_passkey` |
  | `ProviderStepUpRequired` | `provider_step_up_required` |
  | `OidcSignInRefused` | `oidc_sign_in_refused` |
  | `SecretBindingRefused` | `secret_binding_refused` |
  | `SecretUseRefused` | `secret_use_refused` |
  | `TokenOnlyRoute` | `token_only_route` |
  | `CsrfRefused` | `csrf_refused` |
  | `LinkUnusableError` | `link_unusable` |
  | `ResultGoneError` | `result_gone` |
  | `CliGrantRefused` | `cli_grant_refused` |
  | `CliPollTooFast` | `slow_down` |
  | `SchemaMismatchError` | `schema_mismatch` |
  | `NameReservedError` | `name_reserved` |
  | `PayloadTooLargeError` | `payload_too_large` |
  | `AppendConcurrencyLimitError` | `append_concurrency_limit` |
  | `DownloadConcurrencyLimitError` | `download_concurrency_limit` |
  | `ResultPageLimitError` | `result_page_limit` |
  | `ResultFileLimitError` | `result_file_limit` |
  | `TooManyAttemptsError` | `too_many_attempts` |
  | `StorageUnavailableError` | `storage_unavailable` |
  | `StorageRefusedError` | `storage_refused` |
  | `AuditUnavailableError` | `audit_unavailable` |
  | `GraphBusyError` | `graph_busy` |
  | `NoWorkerError` | `no_worker` |
  | `ClientNewerThanServer` | `client_newer_than_server` |
  | any other name | its `code` in the table of [Error codes](../reference/rest-api.md#error-codes) |

- A request that does not fit its route (422, `invalid_request`) answers one sentence in `detail`
  and the list in `problems`, each with `field` (`name`, a path without `body`) and `message`. The list was in
  `detail`, with `loc` and `msg`.
- A path the API does not have answers the code `route_not_found`; `not_found` always means an
  object that does not exist or that you may not see.
- The polling of a device sign-in no longer has `error` beside `code`: read `code`, `slow_down`.
- Under `/v1/`, every error has the Iceberg specification's own shape,
  `{"error": {"message", "type", "code"}}`, also for an unknown path, a wrong method, a body that is
  too large and a refused `Host` or `Origin`.

**Statuses (REST).**

| What | Before | Now |
|---|---|---|
| A limit of your own: a second result page or result file at once, a third open download, a second picture upload | 503 | 429 |
| Your own five unfinished repository checks | 409 | 429 `repository_checks_open` |
| Your own sixteen open table uploads | 409 | 429 `table_uploads_open` |
| The server is busy for everyone | 503 | 503, unchanged |
| `DELETE /api/v1/environments/{name}` | 200 with the environment | 204; `GET /api/v1/environments?deleted=true` has `deleted_at` and `purge_after` |
| `DELETE …/deployments/{repo}/run-as` | 200 with the deployment | 204; `GET …/deployments` has it, with `run_as` |

Each 429 has a `Retry-After` in whole seconds. Deleting an environment revokes the grants given on
it, so someone whose only right was such a grant cannot read the deleted environment afterwards; an
administrator can.

**The SDK.**

- New classes: `BadRequest` (400), `RequestTimeout` (408), `Gone` (410), `RateLimited` (429) and
  `ServerBusy` (503 with a `Retry-After`, both a `RateLimited` and a `ServerError`). The first four
  statuses raised a plain `LakanaError`, so `except LakanaError` still catches them.
- A limit of your own on result pages and result files raises `RateLimited`, which is not a
  `ServerError`: an `except ServerError` around `run.download` no longer catches it. Your own
  sixteen open table uploads raise `RateLimited` too, no longer `Conflict`.
- An exception has `field`, `reason`, `state` and `problems` beside `code`. `error_type` is
  removed; `retry_after` is a number of seconds (`float`) or `None`, no longer the header's text.
- `JobStartsNotRecorded` is a `LakanaError` as well as a `TimeoutError`: put its `except` before
  one for `LakanaError`.
- `client.tables.describe` raises `ServerTooOld` instead of `InvalidResponse` when the server is too
  old to know `label_language`.
- `environments.delete` and `deployments.clear_run_as` return `None`. Read
  `environments.list(deleted=True)` or `deployments.list(environment)` for what they returned.

**Exit codes of the command line.**

| Situation | Before | Now |
|---|---|---|
| A deploy, rollback or run that failed or was cancelled | 1 | 13 |
| A `--timeout` elapsed: a deploy, a run | 1 | 14 |
| A `--timeout` elapsed: a query, maintenance | 9 | 14 |
| A connection or repository test that no worker finished in time | 1 | 14 |
| A request that took too long to arrive (408) | 1 | 14 |
| Rate-limited (429) | 1 | 15 |
| The server cannot serve the request now and says when to ask again (503 with `Retry-After`): it is busy, its storage does not answer, the audit log cannot be written, no worker runs | 11 | 15 |
| Maintenance not applied, because the table changed | 1 | 7 |
| A request the server could not make sense of (400) | 1 | 8 |
| Something that is gone (410) | 1 | 6 |
| An answer that is not the expected JSON | 1 | 11 |
| A download that did not match its manifest | 1 | 17 |
| A connection or repository test that is not `ok`; `lakana job notify-test` whose message was not delivered | 1 | 13 |
| `lakana job notify-test` whose message is still being tried; a sign-in nobody confirmed in time; `lakana server stop` when the instance is still shutting down | 1 | 14 |
| A sign-in cancelled or refused in the browser | 1 | 4 |
| An access file with problems, or a file that cannot be read or written (`lakana access`); `lakana query saved show --sql` when the SQL holds a hidden character | 1 | 8 |
| `lakana access apply` without a terminal, or with `--output json`, and without `--yes` or `--plan-fingerprint`; `lakana bundle init --ui` with an address the interface cannot use | 1 | 2 |
| `lakana env usage` when you may see no environment; the SQL of a saved query that you may not read | 1 | 5 |
| `lakana init --template python` when uv is missing or the lock fails | 1 | 3, or 14 after 10 minutes |
| A table that was created, but whose retention could not be set (`--expire-after`) | 1 | the code of the refusal, such as 5 |
| `lakana server status` when no instance runs | 1 | 12 |
| `lakana server start` when the migration fails, or the server or the worker ends by itself | 1, or the code of the process that ended | 11 |
| Ctrl-C at a question | 1 | 130 |
| `lakana load` of a spreadsheet or JSON array without the `assets` extra | 2 | 3 |
| `--output-file` of `lakana sql`, `lakana query result` or `lakana check rows` cannot write a CSV file or a spreadsheet | 1 | 8 |
| A file named by `--known-hosts-file` or `--ca-file`, the claims of `lakana ci-trust explain`, `lakana.yaml` or the file of `lakana repo host-keys --save` cannot be read or written, is too large, holds something else or exists already | 2 | 8 |
| `lakana init` or `lakana bundle init` where a project or bundle exists already, or in a member of a uv workspace | 2 | 8 |
| `lakana init` or `lakana bundle init` in a folder that cannot be written | 3 | 8 |
| The profile file cannot be read or written | 1, or 3 for its lock file | 8 |
| The data directory of the local instance, its lock file, its master key or its process file cannot be made, read, written or deleted | 2 or 3 | 8 |
| `lakana server reset` for a directory that is no local instance's or has a mount inside | 2 | 8 |
| The data directory of the local instance, its lock file or its master key is a link, belongs to another user or is open to others | 2 | 3 |
| `lakana server start` with a Python without `os.waitid`; `lakana server stop` where it is not supported | 2 | 3 |
| `lakana server start` or `lakana server reset` while the instance runs; `lakana server stop` when it is not certain which process to stop | 2 | 7 |
| `lakana bundle init` when a profile of that name exists | 2 | 7 |
| Another `lakana` process keeps the profile file locked | 3 | 7 |
| `lakana server start` when the port is in use; `lakana server stop` when the process cannot be signalled | 2 | 11 |
| `lakana load`, `lakana table append`, `merge` or `replace` with a file larger than one upload may be | 2 | 10 |
| `lakana load` into a protected environment without `--yes --break-glass --reason` | 2 | 5 |
| `lakana artifact version delete` for a version that is deleted already | 2 | 6 |
| A profile that does not exist, in `lakana profile use` and `lakana profile delete`; an environment that does not exist (`lakana login`), a `--type` the host does not offer (`lakana repo host-keys`) | 2 | 6 |
| A profile that does not exist, named by `--profile`, `LAKANA_PROFILE` or the file's `default_profile` | 3, or 2 without an environment | 6 |
| `--values-stdin` with something else than a JSON object of text | 2 | 8 |
| Standard input that is not UTF-8 text | 1 | 8 |
| A command that needs something the server is too old to have, or an address without a Lakana API: a route | 6 | 16 |
| The same: the columns of a table | 11 | 16 |
| The same: `--label-lang` of `lakana table describe` | 1 | 16 |

1 now means an unexpected error only, and 2 a command line that is wrong whatever the state of the
server and of this machine. A file or folder of this machine that cannot be read or written is 8 in
every command, with the message `Cannot read PATH: reason.` (or `write`, `create`, `delete`).

In the JSON error of `--output json`, `error.type` is the name of the exception's class, so it changes
with the classes: a 503 with a `Retry-After` is `ServerBusy` instead of `ServerError`, and 400, 408, 410
and 429 are `BadRequest`, `RequestTimeout`, `Gone` and `RateLimited` instead of `LakanaError`. Read
`error.code`. `lakana env delete --output json`, and clearing a deployment's run-as account with it,
print `{"status": "ok"}` instead of the object when you may not read it afterwards.

The whole table is in the [command line reference](../reference/cli.md#exit-codes).

### Every list has one shape and one paging (breaking)

A program that calls the REST API itself needs the changes below. What they mean for the command line
and the SDK is in [the note on the command line](#one-shape-for-the-command-line-breaking) and [the
note on the SDK](#one-way-to-page-and-one-order-of-arguments-in-the-python-sdk-breaking).

**The shape.** Every list answers `{"items": [...], "next_cursor": ...}`. The response header
`X-Next-Cursor` is gone. Before, these answered a bare JSON array:

| Area | Lists (under `/api/v1`) |
|---|---|
| Environments | `GET /environments`, and under `/environments/{env}`: `namespaces`, `namespaces/{path}/tables`, `namespaces/{path}/dropped-tables`, `expiring-tables`, `secrets`, `stored-credentials` |
| Work | Under `/environments/{env}`: `queries`, `runs`, `runs/{run_id}/checks`, `jobs`, `deploys`, `deployments`; and `GET /queries/environments`, `GET /workers` |
| Artifacts | Under `/environments/{env}`: `artifacts`, `namespaces/{path}/artifacts/{name}/versions` |
| Access | `GET /principals`, `/principals/{name}/grants`, `/principals/{name}/tokens`, `/groups`, `/groups/{name}/members`, `/grants`, `/tokens`, `/task-tokens`, `/row-filters`, `/column-masks`, `/access/managed-scopes`, `/ci-trust-rules` |
| Sign-in | `GET /sign-in/notices`, `/invites`, `/recovery-links`, `/principals/{name}/sessions`, `/principals/{name}/passkeys`, `/principals/{name}/recent` |
| Instance | `GET /repositories`, `/package-indexes`, `/connections/environments`, `/settings/configuration` |

These were objects already, and a field has another name:

| List | Before | Now |
|---|---|---|
| `GET /environments/{env}/search` | `results`, `limit`, `offset`, `has_more` | `items`, `next_cursor`; the parameter `offset` is gone and refused with 422, send `cursor` |
| `GET /environments/{env}/search/kinds` | `kinds` | `items`, `next_cursor` |
| `GET /environments/{env}/orphans` | `orphans` | `items` |
| `GET /environments/{env}/jobs/{job}/tasks/{task}/attempts` | `attempts` | `items` |
| `GET /principals/{name}/permissions` | `permissions` | `items`, `next_cursor` |
| `GET /tables/languages` | `languages` | `items`, `next_cursor` |
| `GET /runs/failed`, `GET /home/attention` | `truncated` | `next_cursor`, which is `null` when nothing was cut |

**The paging.** Every list takes `limit`, 1 to 1,000 and 100 by default, and `cursor`. So a list
that answered everything in one request now answers its first 100 entries: follow `next_cursor`
until it is `null`. The most was 200 on most lists, 500 on the audit log and an artifact's uploads
and 100 in the search. These defaults changed:

| List | Default before | Default now |
|---|---|---|
| `GET /tables`, `GET /saved-queries`, `GET /environments/{env}/saved-queries`, `GET /environments/{env}/checks`, `GET /runs/failed` | 50 | 100 |
| `GET /home/attention` | 50, fixed | 100 |
| The attempts of a task, `GET /environments/{env}/search` | 20 | 100 |

`limit` of the [graph](../reference/graph.md) routes is 1 to 500 as before, now stated in the
OpenAPI document.

**The cursor.** A cursor belongs to its list, its filters, its order and the person who got it;
with any other it is refused with 422, `cursor_mismatch`. `limit` may change between two pages. The
search, the glossary's terms and the lists of tables read texts in the reader's language, so their
cursor belongs to that language too: send the same `lang`, or the same `Accept-Language` header,
with every page. `POST /environments/{env}/connection-tests` takes only the cursors it gave out
itself, no longer one of `GET /environments/{env}/connections`. A
cursor from before the upgrade is refused: start that list again
([Paging](../reference/lists.md#paging)).

**The namespaces a task token sees.** `GET /environments/{env}/namespaces` gives a task token the
namespaces its scope covers. Before, it answered 403 as soon as a page held any other.

**The count of hidden results.** `hidden` of `GET /environments/{env}/checks` counts the check
results left out between the start of the page and its last entry, or up to the end of the list on
the last page. Before, it counted those among a fixed number of results read. Added up over all
pages, it is every result left out, each counted once.

### One spelling for every value (breaking)

A program that compares one of these values needs the new one. Migration `0108` rewrites the trigger of
the stored runs and of the starts that wait:

| What | Before | Now |
|---|---|---|
| The trigger of a run and of a waiting start, the filter `?trigger=` (`--trigger`), the `trigger` in a job's notification | `api`, `manual` | `on_demand`; `triggered_by` says who asked |
| The direction of `GET …/graph/lineage`, `lakana graph lineage --direction` and the `side` column | `up`, `down` | `upstream`, `downstream` (`both` stays) |
| The kind of a connection, also in the graph, in a lineage and in a Python asset's `conn.kind` | `sqlite-file` | `sqlite_file` |
| `principal_type` of a grant, a row filter and a column mask | `user`, `service` | `USER`, `SERVICE_ACCOUNT` |
| `lakana principal create --type` | `user`, `service-account` | `USER`, `SERVICE_ACCOUNT` |
| The `state` of a job in REST, the SDK and `--output json` | `waiting to start`, `no schedule`, `no run principal`, `run principal unusable` | `waiting_to_start`, `no_schedule`, `no_run_principal`, `run_principal_unusable`; the tables of the command line print the words as before |
| The id of a snapshot in REST and `--output json` | a number | text, for example `"4589123456789012345"` |
| The same in the SDK: `snapshot_id`, `checked_snapshot_id`, `source_snapshot_id`, `target_snapshot_id`, the values of the `snapshots` of a `ModelInput` and a `ModelDriftResult`, and `reference_snapshot_id` in the `band` of a health signal | `int` | `str` |

- **Still accepted until 1.0.0,** with a deprecation notice: `sqlite-file` as the kind of a new
  connection, and the old words of `--type`. The other old values are refused, and the message
  names the allowed ones.
- **Snapshot ids** are text because many programs round a whole number of 64 bits. Compare them as
  text, or convert them with `int(...)`. The Iceberg REST catalog under `/v1/` keeps numbers.
- **A job** in REST and in the SDK (`Job`) no longer has `cron`, `timezone`, `paused` and
  `next_run_at`: read them from its trigger of kind `schedule`, in `triggers`.
- **The impact of a key:** the query parameter `key` of `GET …/graph/impact` is `is_key`. A request
  with the old `key` is refused with 422, whose `field` is `key`. The SDK's
  `impact(key=True)` and `--key` stay.
- **`sort` and `order`** of every list are enums in the OpenAPI document. An unknown one is still
  422, now with the code `invalid_request` and the allowed values in `problems`.
- **201 instead of 200** answer the commit of a table upload
  (`POST …/tables/{name}/uploads/{upload_id}/commit`), `POST /api/v1/sign-in/setup-link` and
  `POST /api/v1/sign-in/local-link`.
- **The audit log** keeps the words that its events were written with; only new events have the new
  ones. A search over the log for `api` or `manual` finds the older runs.

A result's preview now shows a column of a type that Lakana does not know, for example one of a
database extension, by what it is stored as, like the CSV and xlsx files do. Before, bytes were
printed as Python text, and a list of them failed. A value that the preview cannot show, such as a
list of unions with such a type in them, reads `(not shown: TYPE)`; before, the preview failed.

### The `json` message of a job has new field names (breaking)

A program that receives [a job's notifications](../how-to/get-told-when-a-job-fails.md#the-fields-of-a-json-message)
in the `json` format needs a change. The text of `slack` and `teams` messages stays the same.

| Field | Before | Now |
|---|---|---|
| The version of the format | `version` is `1`, but not in `drift` | `version` is `2` in every message |
| The version of the model, in `drift` | `version` | `model_version` |
| The commit | `commit` | `commit_sha` |
| The assets whose task failed | `failed_tasks` | `failed_assets` |
| No value in `commit_sha`, `run_id`, `trigger`, `finished_at` or `status` | `""` | `null` |
| The signal, in `health` and `drift` | only in the words of `alert` | `signal` |
| Whether it fired or could not be judged, in `health` only | only in the words of `alert` | `state`: `fired` or `no_metrics` |
| Whether a feature or a prediction of the model moved, in `drift` only | only in the words of `alert` | `kind`: `feature` or `prediction` |
| Its columns, in `health` and `drift` | only in the words of `alert`, at most ten | `columns`, all of them |

**Before the upgrade,** change the receiver so that it takes both forms. A message that has
`commit_sha` is in the new form. Do not decide by `version`: in a `drift` message of 0.25.0 it is the
version of the model, which can be `2` too. The headers and the signature did not change.

**During the upgrade,** a message is written when it is sent, not when it is queued. One that waits
at the upgrade is still sent, in the new form and with the `delivery_id` it had. If an earlier
attempt reached the receiver in the old form, the same `delivery_id` arrives in both.

**After the upgrade,** once no worker of 0.25.0 runs, take the old form out of the receiver.

### Task messages have their own loggers

What the worker logs about a task's checks, its lease and its log file comes from the loggers
`lakana_worker.task_checks`, `lakana_worker.task_lease` and `lakana_worker.task_logs`. It came from
`lakana_worker.tasks`: a filter on that name needs the three others too.

### Each query, attempt and snapshot names the versions that ran it

From this release on, a query and an attempt keep the version of DuckDB and of Lakana that ran them, and a snapshot that Lakana writes has
`lakana.version` and, when a query computed its rows, `lakana.engine-version` in its summary ([See
which versions ran it](../how-to/find-a-run.md#see-which-versions-ran-it)). What ran before shows
**Not recorded**.

### One list of the names Lakana stores

[Stored names](../reference/stored-names.md) lists every `lakana.*` name in a table's properties and
snapshots.

- **The record of the files an asset read** is sent under `lakana.files-read`. The server still
  reads `lakana.files_read`, which a project locked to an earlier `lakana` sends; an older server does
  not know the new name.
- **An Iceberg client's snapshot summary** may carry no `lakana.*` entry at all. Lakana removes
  every one; the commit itself still goes through.
- [The stability promise](../reference/stability.md#stored-formats) now says that the layout of data
  files and the folders of the artifact store may change in any release. Read a table through the
  catalog and an artifact through the API.

### Four addresses of the web interface are promised

[Deep links](../reference/deep-links.md) names the addresses of a table, a run, a query and a model
version. Links to them keep working from v1.0.0.

### The web interface shows values it does not know

A value that the interface does not know is shown as the server sent it. Such an outcome of a
connection test is no longer named "failed". The page of a project version shows how a run
writes each table.

### When a token was last used is accurate to about a minute

Lakana writes that time at most once a minute. On a local instance a request no longer fails when it
cannot be written because the other process holds the database. The time can then be missing or old for a
token that was used; [the audit log](../reference/access.md) has the record to rely on. Other writes
wait up to 30 seconds for the database instead of 5.

## Notes for 0.25.0

### Table names that end in two underscores and a word are Lakana's (breaking)

No migration. Lakana keeps table names that end in two underscores and a word, such as
`x__params` or `orders__v2`, for tables of its own, such as a model's `<model>__params` and
`<model>__metrics`. A new table, view, external table, artifact or asset with such a name is now
refused, with a name to use instead: ``` Table name `orders__v2` ends in two underscores and a word, which Lakana keeps for its own tables (such as a model's `__params`); choose another name, for example `orders_v2`.```
The REST API answers `422` with the code `name_reserved`, also for a rename
or an undrop to such a name and over the Iceberg REST catalog, and a deploy of an asset with such
a name fails, naming the file. Names with `__` in the middle (`raw__orders_2024`) and namespaces
are not affected. `openapi.json` declares the rule as a `pattern` on the fields that name a new
table.

**Tables, views and artifacts you already have keep working until 1.0.0,** which refuses them
too: they are read, written, listed, dropped, restored, deployed and rebuilt (`lakana table
rebuild`) as before, and a run of an asset a current deployment declares under such a name may
create a table, view or external table under it, with a warning in the server's log (a new
artifact under such a name is refused at its first upload). The server lists each one in a
warning in its log at start, with what to do:

- **A table, view or external table:** rename it, such as
  `lakana table rename --parts gold orders__v2 --to orders_v2 --env prod`. A rename keeps the
  table's grants, row filters, column masks and history; then rename the asset's file in git, and
  change the queries and views that named the old name.
- **An artifact or a model,** which cannot be renamed: store it under a new name (rename its asset
  in git and run it, or `lakana artifact upload`), then drop the old one with
  `lakana artifact drop models.churn__v2 --env prod`.

### Query results are bounded at their decoded size

`LAKANA_QUERY_LIMITS__MAX_RESULT_BYTES` (256 MiB by default) and
`LAKANA_QUERY_LIMITS__MAX_BATCHED_RESULT_BYTES` now count a result at the size a reader gets it: the
label of an `ENUM` column counts in every row, as the same text in a `VARCHAR` column does. A result
with `ENUM` columns can count several times what it did and can now be refused, with the message you
know from other large results; select fewer rows or columns, or raise the limit.

A CSV or xlsx file of a result holds at most 8 times `LAKANA_QUERY_LIMITS__MAX_RESULT_BYTES`; an
xlsx file counts at the size of its sheet before it is compressed. One row may take at most 64 MiB
of memory to write, whatever that setting is: about 64 MiB of text, 32 MiB of binary data, 21 MiB of
text inside a list or a struct, 1,600,000 whole numbers in one list, or 250,000 small structs in one
list. A larger one is refused with a message that names the Arrow download, which has no such
limits. Files within the limits are the same as before.

The names and types of a result's columns, the field names inside structs included, may take at most
64 MiB. They count once for a result, not in every row; 2,000 columns with ten fields each take
about a tenth of it. A query with more fails, a write as well; select fewer columns or give them
shorter names. The columns of a view or an external table may take at most 1 MiB, as the catalog
stores them; 2,000 columns with ten fields each take about 0.7 MB. An external table that exists
keeps working, and a view until it is replaced, as a project's run does. For a result that a Python
asset reads in batches, the bytes of the stored files now count towards
`LAKANA_QUERY_LIMITS__MAX_BATCHED_RESULT_BYTES` (64 GiB by default) too.

### `lakana table append`, `replace` and `merge` check a file's size while they read it

A Parquet or Arrow file whose rows take more than one upload may (`LAKANA_APPEND__MAX_BYTES`, 256 MiB
by default) is now refused while it is read, before anything is sent, as `lakana load` refuses it.
Before, the server refused it after the upload. The message names the limit. A directory of Parquet
files is still read as one table; the rows of all its files count together.

### Registering an external table reads the start of a large file

Registering an external table reads the first file that matches, to learn the columns: the first
4 MiB of a CSV file, a JSON file up to its first 256 MiB, and only the footer of a Parquet file. A
column or a type that first appears later in the file is not in the columns that Lakana shows; a
query still reads the whole files. Tables registered already are not affected.

### A merge reads at most 512 MiB of the table's matching rows

`LAKANA_RUN__MAX_HISTORY_OPEN_BYTES` (512 MiB by default) now also bounds a merge: the rows of the
table whose key the merge matches, as Arrow data. A merge that matches more is refused, and nothing
is written; the message names the setting. Merge fewer rows at a time, or raise it on the server
(Python assets, the SDK and the CLI) and the workers (SQL assets) if their memory allows it.

### An asset can read its own run

`ctx.run` gives a Python asset the id, commit, environment, start time, scheduled time and attempt
number of its run ([The run](../reference/python-assets.md#the-run)). It needs a server and workers of
this release and a project locked with the `lakana` of this release.

A run started with `lakana runs resume` now keeps the scheduled time of the run it resumes. Before,
its `scheduled_for` was empty in the API and in `lakana runs show`. An asset that
scores with a model or reads outcomes now works as of that scheduled time, no longer as of the
resumed run's own start: the time features are read at, the predictions' `scored_at` column and the
cut-off for outcomes. Resume a failed run before the next one: if a newer run has succeeded since,
resuming the older one writes the older day's data over the newer in a table that is replaced, and
adds rows with an older `scored_at` to one that is appended to, which a reader that keeps a
watermark on that column skips. Start a fresh run instead.

### statsforecast and sktime models are stored without pickle

An asset that returns a statsforecast or sktime model without a `format` used to fail; its model is
now stored in the new format `skops-arrow`
([Models](../reference/models.md#storing-a-version)). `format="pickle"` still works, and versions
stored before are unchanged. Upgrade the server first: an older server refuses to store a version in
a format it does not know. Then lock the projects that train and those that load such a model with
the `lakana` of this release; an older one refuses to load the version, naming the format. Only
statsforecast's `SeasonalNaive` needs no setting; for any other forecaster the refusal names the
types to list under `models.skops_trusted`. No migration.

### A model whose run principal may not write its tables fails once

A model asset whose run principal may not create or write the model's `<model>__params` and
`<model>__metrics` tables used to store a version on every attempt, each untracked, and the
retries could push older versions out under `keep_versions`. The commit now checks those rights
before it stores the version and refuses with `model_tracking_not_granted` (403); the task fails
once and is not retried
([Params and metrics in SQL](../reference/models.md#params-and-metrics-in-sql)). Give the run
principal `CREATE_TABLE` and `WRITE_TABLE` on the model's namespace. A table under either name that
the model did not create is refused before a version is stored too, with 422 and code
`model_tracking_not_own`. A tracking write refused after the version is stored (a lockdown, a
grant revoked in between, an attempt superseded or cancelled) used to answer 201 with
`tracked: false` and be retried; it now answers 403 with code `model_tracking_refused`, the version
stays stored and untracked, and the task is not retried.

### A command line or SDK newer than the server is refused in words

The SDK and the command line now send their version with every request
(`X-Lakana-Client-Version`), and a server whose minor version is older than theirs refuses them
with a 400, `client_newer_than_server`, whose message names both versions and how to go on:
upgrade the server, or install the `lakana` of the server's minor version. "Upgrade the server
before the CLI and the SDK" has always been the order; it is now enforced, in words, instead of
a missing route or field failing later. The SDK raises `lakana.errors.ServerTooOld` and the
command line exits 16. A patch release of either side, an older client, the web interface and
other engines are never refused ([Versions that work
together](../reference/stability.md#versions-that-work-together)). From v1.0.0 a project's
`uv.lock` may also name an older minor `lakana` than the worker's.

### Every error answer carries a `code`

An error answer of the platform API now has `code` beside `detail` and `type`: a stable name in
lower snake case, such as `not_found`, `permission_denied` or `model_commit_task_only`, and
`invalid_request` for a request that does not fit its route ([REST API](../reference/rest-api.md)).
A path the API does not have and a wrong method answer `not_found` and `method_not_allowed`. A
failure the server did not expect now answers JSON, 500 `internal_error`, instead of plain text,
and its message names no detail of the failure. Nothing is removed and no status changes, so
every client keeps working. The SDK's exceptions
have it as `code`, and the CLI's `--output json` error shows it. Tell refusals apart by `code`
from now on: `type` will be removed before v1.0.0.

### SQL that takes too many steps to process is refused

Reading a SQL statement now has a limit on its work. Ordinary SQL is not affected, wide queries
included. A statement past the limit is refused at once, with `The query takes too many steps to
process` or a similar message. That happens to:

- a statement with thousands of `WITH` clauses or `LATERAL` items (from about 2,800) or of
  `UNION ALL` branches (from about 3,300);
- a `PIVOT` whose lists combine into more than about 30,000 columns;
- a query whose views together hold more than about 200,000 characters of SQL;
- function calls, subqueries or column aliases that build on each other very many times.

An asset whose column lineage is too long to trace, for example a sum of about 5,000 columns or a
statement with about 2,000 `LATERAL` items, stays deployed, but its project's next deploy is refused
until you split it. A query like that still runs, and its lineage is not recorded.

Upgrade the server and every worker together, so that both apply the same limit.

### New passkeys may use ES384

The server now also accepts passkeys that sign with ES384, and a browser or security key may choose
it for a new one. Existing passkeys keep working. If you go back to an earlier release, a person who
added such a passkey cannot sign in with it there.

### Building a project's environment is stricter about broken packages

The images now carry uv 0.14, which refuses packages that uv 0.13 still installed. With the
Compose bundle, the upgrade builds every project's environment anew at its next Python task, and a
project that locks such a package fails then. Packages from PyPI are rarely affected, a private
package index more likely. The task's log shows which case it is:

- **`Size mismatch`:** the index reports a file size that is too small, and `uv.lock` has it as
  `size`. Correct the size on the index and run `uv lock --refresh`, or delete the wrong `size`
  from the file's entry in `uv.lock`; then commit and deploy. uv's setting `ignore-file-sizes` has
  no effect here, because the worker does not read a project's uv settings.
- **`multiple entries for the same output path`** or **`Invalid entry point name`:** the wheel
  holds the same path twice, or a script with an invalid name. Publish a corrected version, or
  choose another one, run `uv lock --upgrade-package NAME`, commit and deploy.

### Clients keep values they do not know

Statuses, kinds, event types, reasons and formats are [open lists](../reference/stability.md#open-lists):
a newer server may add a value, and Lakana's own clients now keep it instead of failing or
dropping it. `Job.triggers` in the Python SDK now also holds a trigger of a kind the SDK does not
know (it used to be left out), so code that reads every trigger should allow for a kind besides
`schedule`, `deploy` and `on_demand`. `lakana search --kind` and `--model-kind`, `lakana audit
list --kind` and `lakana connection create --kind` pass a value they do not list on to the server,
which refuses one it does not know; `lakana connection create` and `update` send the options of
such a kind as given. `lakana login --device` waits through a sign-in state it does not know, up
to the code's expiry. The web interface shows such a value by its code, beside a new neutral glyph.

### Name a model's versions per environment

A project that trains a model can name its versions per environment in `lakana.yaml`, under
`environments.<env>.models.pointers` (`gold.churn_model: {champion: 3, challenger: 5}`); the deploy
checks each pointer and records every move, and promoting is a commit and a deploy
([Pointers](../reference/models.md#pointers)). Migration `0100` adds the empty table
`ml_model_pointers` and the column `deploy_runs.pointer_moves_json`; migration `0101` adds
`ml_model_pointers.seq` (the place of each period in its pointer's history; existing rows are
numbered by when they were set, a replaced row before the one that replaced it) and
`ml_model_pointers.replaced_by_principal` (who moved or removed a pointer, empty for rows closed
before); nothing else has to be filled. A deploy's answer gains `pointer_moves`, and the audit log the event `MODEL_POINTER_MOVED`.
A model's pointers and every move they made are read with `lakana model pointer list`, `show`
and `history`, `client.models.pointers` and three new routes; a model and a model version gain
`pointers`. A version
a pointer names can no longer be deleted by hand (409, `model_version_pointed`), and
`keep_versions` keeps it besides the newest versions. A project with pointers deploys manifest
version 17, as one with any `models:` does. `lakana rollback` restores the pointers of the commit
it rolls back to, and is refused when one of them can no longer be restored. So a rollback to a
project version deployed before this release, or to any commit whose `lakana.yaml` sets no
`models.pointers`, removes every pointer of the repository, and a scoring asset that reads one by
name then fails, as after an undeploy; `lakana rollback` lists the removals only once they are
done. A past commit cannot be changed, so instead of rolling back to one without pointers, deploy a
new commit that brings back the earlier code and keeps the pointers in its `lakana.yaml`. Dropping
a model removes its pointers and their history (the audit events stay). Going back drops the table and the
column, with every pointer and its history; the model versions stay.

### A/B tests of a model, started by a deploy

A project that trains a model can start an A/B test of it per environment in `lakana.yaml`, beside
its pointers: `environments.<env>.models.ab_tests` (`gold.churn_model: {name: retention_jan,
split: {challenger: 10%}}`). The deploy checks the test and records every start, change of share,
end and resumption, with its commit, and audits each one as `MODEL_AB_TEST_CHANGED`
([A/B tests](../reference/models.md#ab-tests)). While a test stands under its name, a deploy that
moves or removes a pointer of its model is refused: end or rename the test in the same commit.
Migration `0103` adds the empty table `ml_ab_tests` and the column
`deploy_runs.ab_test_changes_json`; nothing has to be filled. A deploy's answer gains
`ab_test_changes`, and a project version's manifest hides the test of a model you may not read
(`hidden_ab_test_models`). A project with A/B tests deploys manifest version 17, as one with any
`models:` does. Going back drops the table and the column, with every test and its history.

### Score in an A/B test

A scoring asset takes part in its model's A/B test with
`lakana.model_input("gold.churn_model", act="champion", split=["customer_id"])`: both versions
score every row, `act` follows each entity's group, and `prediction_columns()` adds `ab_test` and
`ab_group` ([Scoring in an A/B test](../reference/models.md#scoring-in-an-ab-test)). Such a
project deploys manifest version 17 and its tasks get task description version 7, as other model
readers do: upgrade the server and every worker first, and lock the project with the `lakana` of
this release. An asset without `split=` is unchanged; one that acts on a pointer of a model with
a standing test is deployed with a warning. Migration `0105` adds the empty table
`ml_ab_test_runs`, the group sizes of each run; nothing has to be filled. Going back drops it,
with every size.

A model's tests, every change and the group sizes of each run are read with `lakana model
ab-test list`, `show`, `history` and `run list`, `client.models.ab_tests` and four new routes
under `…/models/{name}/ab-tests` ([Reading a model's A/B
tests](../reference/models.md#reading-a-models-ab-tests)); `lakana model show` names the test
that runs. Migration `0106` numbers each recording of group sizes, so that runs recorded within one
second keep the order they were recorded in; it numbers the sizes already stored by the time each
run recorded them. Going back drops the numbers.

### Join outcomes to any time-stamped table

`lakana.outcome_set(spine=..., outcome=..., within="30d")` gives an evaluation asset the rows of a
table with the first outcome after each row's time, and `at="target_date"` the outcome at a
forecast's target time; each row says whether its outcome is `known`, still `open` or `missing`
([Outcome sets](../reference/python-assets.md#outcome-sets)). Such a project deploys manifest
version 17 and its tasks get task description version 7, as other model assets do: upgrade the
server and every worker first, and lock the project with the `lakana` of this release. A bound
task token also reads the two tables of an outcome set. A project without one is unchanged.

### The ML tutorial

Learn › Advanced now teaches machine learning in two parts that build on one project:
[Train a model and score with it](../tutorials/train-a-model.md) (features from gold facts and
dimensions, a training set, a model in a safe format, a champion, scheduled scores in gold, who
sees what, and lineage) and [Compare, test and watch a model](../tutorials/compare-test-and-watch-a-model.md)
(a challenger in shadow, `lakana model compare`, drift and an A/B test). The first part keeps its
address, but no longer stores a model with `output="artifact"` and `joblib`; that path is in
[Train a scikit-learn model and score with it](../how-to/models-with-scikit-learn.md) and
[Artifacts](../reference/artifacts.md). [Machine learning in Lakana](machine-learning.md) explains
the choices behind both parts. Nothing changes in Lakana itself.

### Compare a model's versions from the command line

`lakana model compare NAME` puts versions of a model side by side on their metrics, champion and
challenger by default, and lists the comparison tables your assets write downstream of the model
with `lakana.compare` and `lakana.compare_groups`, each with the command that shows its rows
([Comparing versions from the command line](../reference/models.md#comparing-versions-from-the-command-line)).
It reads the server's list of a model's comparison tables, so it needs a server of this release.
Nothing else changes.

### Compare the groups of an A/B test

`lakana.compare_groups(frame, outcome=..., kind="proportion")` gives each group of a test its
outcome rate or mean, the counts it rests on, and the difference from the control with an
interval ([Comparing the groups](../reference/models.md#comparing-the-groups)). It runs in the
task, so only the project's `lakana` has to be of this release; nothing on the server changes.

### Watch a model for drift

A version's training data is profiled when the version is stored. Each scoring run's features
and predictions are then compared with it, and a job's `notify:` hears a `drift` message when a
column drifts ([Drift](../reference/models.md#drift)). Migration `0104` adds the empty table
`ml_drift_results` and the column `notification_deliveries.ml_drift_result_id`; nothing has to
be filled. A version stored before the upgrade has no training profile, so its features are
compared from its next training on. Going back drops the table and the column, with every
result.

### `lakana run` waits for the drift its run queued

The worker that ran a task profiles the table and model drift its writes queued right after the
task, and the run could end before that: a `lakana model drift list` or `lakana table health`
issued right after `lakana run` could miss the run's results. A run now carries `drift_due`, the
profiles its workers are still judging (also in lists; 0 from an older server), and `lakana run`,
`lakana job run` and `client.runs.wait` wait until it is 0, within their `--timeout` or `timeout`;
the run's status and `finished_at` are unchanged. A run whose drift takes a while prints
`Judging the drift the run's writes queued  N profiles due` once. The wait is usually a few
seconds and at most a task's own profiling (10 profiles of up to 2 minutes each); a script that
passes `--timeout` keeps its bound, which now covers the drift too. Migration `0107` adds the
nullable column `task_runs.drift_worker`; nothing has to be filled. Going back drops it, and the
wait with it. Upgrade the workers with the server: an older worker never names itself, so nothing
waits for its profiles.

### Score with a pointer, and shadow-score a challenger

A scoring asset can read the version a pointer names, `"gold.churn_model@champion"`, and score
with a challenger beside it in the same run:
`lakana.model_input("gold.churn_model", act="champion", shadow=["challenger"])` calls the
function once per pointer and writes every call's rows to the one table, told apart by the
opt-in `predictions=lakana.prediction_columns()` (`model_version`, `model_pointer`, `act`,
`scored_at`) ([Shadow scoring](../reference/models.md#shadow-scoring)). Such a project deploys
manifest version 17 and its tasks get task description version 7, as other model readers do:
upgrade the server and every worker first, and lock the project with the `lakana` of this release.
A project that pins or reads the latest version is unchanged. A deploy now warns when a plain
model input reads a model whose environment names a `champion`, and when a pointer an input reads
is not set. A table write may now name several versions of one source (`source_versions` takes a
list), and its lineage records an edge per version; a client that sends one number is unchanged.

### A refused input read of a Python asset is `permission_denied`

When the run's principal may not read a Python asset's input (a table, a training set or an
artifact version), the task now fails with the failure code `permission_denied` instead of
`build_failed`, and the message of a refused table input adds who grants the read
(`The run's principal needs READ_TABLE on TABLE: ask an administrator of the environment to grant
it (lakana grant create), or to bind another run principal (lakana deployments set-run-as).`).
Failures recorded before keep `build_failed`. A script or alert that matched such a failure on
`build_failed` should match `permission_denied`. The code comes from the `lakana` package a
project locks: a project locked with an earlier `lakana`, or run by an earlier worker, still
records `build_failed` until both are upgraded. See
[Why did it fail?](../reference/why-did-it-fail.md).

### A refused write of a Python asset is `permission_denied`

When the server refuses the run's principal the write of a Python asset's result (its table, or
its artifact or model version), the task now fails with the failure code `permission_denied`
instead of `build_failed`, as a refused input read does since the note above. A refusal that the
asset's own code meets (its own call to the API) stays `build_failed`. Failures recorded before
keep `build_failed`. A script or alert that matched a refused write on `build_failed` should match
`permission_denied`. The code comes from the `lakana` package a project locks: a project locked
with an earlier `lakana` still records `build_failed` until it is locked again. See
[Why did it fail?](../reference/why-did-it-fail.md).

### A Python task's read can be stored in parts

Migration `0095` adds two nullable columns to the query runs: the rows of one part a task asked
for, and how many parts the worker stored. Every run from before stored its result whole and keeps
both empty; nothing has to be filled. One setting is new,
`LAKANA_QUERY_LIMITS__MAX_BATCHED_RESULT_BYTES` (64 GiB by default), the most a result stored in
parts may take in all (a task's read with `batch_rows`, the first piece of batched Python assets).
See [Settings](../reference/settings.md).

### A table write can be sent in parts

Migration `0096` adds the empty table `table_uploads`; nothing has to be filled. A writer with
more rows than one request may carry (`LAKANA_APPEND__MAX_BYTES`) can begin an upload, send the
rows in parts and commit them as one snapshot (`client.tables.begin_upload`, four new routes under
`.../tables/{name}/uploads`). The parts wait in the environment's storage under
`_artifacts/table-uploads/` until the commit; an upload that is never committed expires one
`LAKANA_TABLES__UPLOAD_TTL_SECONDS` (one hour, new setting) after its last part, and the worker's
hourly sweep deletes it. Set the new setting on the server; the workers need nothing. If you go
back to the release before, the parts of uploads open at that moment stay in storage under
`_artifacts/table-uploads/`, which it neither reads nor deletes: delete that directory. See
[More rows than one request](../reference/load.md#more-rows-than-one-request).

### Train a model in a Python asset

An asset can train a model with `@asset(output="model")` and return `lakana.Model(...)`; Lakana
stores it in a safe format (skops, LightGBM's text, XGBoost's JSON, or pickle when the asset asks
for it) as a new version of the model, with what it was trained on, and `lakana.log_metrics` and
`lakana.log_params` record metrics and params ([Models](../reference/models.md#storing-a-version)).
Its project deploys manifest version 17 and its tasks get task description version 7: upgrade the
server and every worker first, and lock the project with the `lakana` of this release. A project
whose `lakana.yaml` declares the new `models:` section deploys version 17 too. `output="artifact"`
is unchanged, and so is every other project's manifest and every other task's description.

### A model's params and metrics in SQL

Each version a model asset stores also appends its params and metrics to two tables beside the
model, `<model>__params` and `<model>__metrics`, written only by Lakana
([Params and metrics in SQL](../reference/models.md#params-and-metrics-in-sql)). Migration `0099`
adds columns to `ml_model_versions` that say whether a version's rows are written and where. A
model lives under `bronze`, `silver` or `gold`, where its tables can be created, and the deploy
refuses an asset, or an existing table, view or artifact, that holds either name. Nothing changes
for projects without a model, and manifest version 17 stays.

### A project version no longer shows a training set's tables to a reader who may not read them

A reader of a project version who may not read one of an asset's tables got the asset's entry
without its SQL, references and inputs, but with its `training_sets`, which name the same tables.
From 0.24.0, which added training sets, until this release such a reader could see the names of the
spine and feature tables there. The entry now leaves out `training_sets`, `scoring_sets`,
`model_selectors` and `predictions` with the references. Nothing to do; a reader who may read
every table sees them as before.

### Score with a model's features

A Python asset can read a model as an input (`inputs={"model": "gold.churn_model"}`, or pinned to
a version as `"gold.churn_model@7"`) and gets it loaded as `lakana.Model`, and
`lakana.scoring_set(spine=..., model="model")` gives it the rows to score with exactly the features
of the version it loads ([Models](../reference/models.md#loading-a-model)). Such a project deploys
manifest version 17 and its tasks get task description version 7, as a model asset's do: upgrade
the server and every worker first, and lock the project with the `lakana` of this release. A model
stored with pickle is loaded only when the reading project lists it under `models.load_pickle` in
its `lakana.yaml`. An asset that reads a plain artifact keeps its manifest and its description.
A bound task token now also reads the tables of its scoring sets, and its refusal of another table
says "the tables of its training, scoring and outcome sets". The new `lakana model list` and `lakana model
show` commands show models, and `lakana model version list` and `lakana model version show` their
versions.

### Model versions in the artifact store

Migration `0098` adds the empty table `ml_model_versions`, the record of each model version: its
format, whether loading it runs code, its features, training sets and the snapshots its training
read, its params and its metrics. Nothing has to be filled: no artifact from before is a model, and
every artifact keeps working as it did. Five routes are new (`.../models`, see
[Models](../reference/models.md)), with `client.models` in the SDK and the audit event
`MODEL_VERSION_ADDED`. An artifact upload to a model's name is refused; only a run of the asset
that trains it stores a version ([Train a model in a Python asset](#train-a-model-in-a-python-asset)). Going
back drops the table and every record in it; the model versions stay as plain artifact versions
that the release before can read and download.

### A task's read keeps the snapshots it read

Migration `0097` adds two nullable columns to the query runs: for a task's read that succeeded,
the snapshot of every table it read (directly or through a view), and the tables a row filter or
column mask applied to. Every run from before, and every query a person runs, keeps both empty;
nothing has to be filled, and nothing you see changes. They are what a trained model will record
as the data it learned from. Going back drops both columns and what the task reads since the
upgrade kept in them.

### Python assets can read and write in batches

A Python asset can read an input in batches (`lakana.batched`) and yield its result in batches,
for a table larger than the task's memory. Its project deploys manifest version 16 and its tasks
get task description version 6: upgrade the server and every worker first, and lock the project
with the `lakana` of this release (an earlier `lakana` refuses the description and says which
field). Every other project keeps its versions. See [Batches](../reference/python-assets.md#batches)
and [Score a large table in batches](../how-to/score-a-large-table.md).

## Notes for 0.24.0

### New API tokens expire after 90 days (breaking)

No migration. A personal or service-account token issued from this release on expires: after 90
days unless its request says otherwise (`lakana token issue NAME LABEL --expires-in 30d`,
`expires_in_days` over REST, **Expires** in the web interface), and at most after the instance's
maximum, 90 days for people and for service accounts unless an administrator raises it (up to 365
days, in Settings → Sign-in, **API tokens**). A longer expiry is refused with `422` naming the
limit. A token that never expires (`--expires-in never`, `no_expiry`) is refused unless an
administrator allows it for the instance there (off by default); each one is then recorded in the
audit log as `PAT_ISSUED` with `no_expiry: true`. Widening these rules, a longer maximum or
allowing tokens without expiry, takes the web interface and a passkey touch: a token, the command
line's included, is refused with `403`. With a token an administrator may only narrow them
(`lakana sign-in settings --token-max-days DAYS --service-account-token-max-days DAYS
--no-tokens-without-expiry`).
`lakana login`'s token keeps its 90 days, or the shorter maximum.

**Tokens you already have keep working, without expiry, until you revoke them.** The token lists
(`lakana token list`, `lakana token list --all`, Settings → Access → Tokens and your own API
tokens) now show `exceeds_policy` (**Exceeds policy** in the web interface) for every token that
lives longer than a new one may, so you can find them. To give one an expiry, replace it: issue a
new token, put it where the old one is used (a CI secret, a script's `LAKANA_TOKEN`, a profile with
`lakana login`), and revoke the old one. `lakana token list --all` shows `exceeds_policy` as
`True` for the old tokens; `lakana token issue NAME LABEL` makes the new one (90 days, or
`--expires-in` up to the maximum); `lakana token revoke NAME KEY_ID --yes` ends the old one.

Scripts and CI jobs that store a token for good must now replace it before it expires: seven
days before, `lakana whoami` and the web interface show a notice, and an expired token answers
`401` with its date and the next step ("issue a new one with `lakana token issue`"). An instance
that needs tokens without expiry allows them explicitly, as above. The operator's bootstrap token
is unchanged and never expires; CI and task tokens were already short-lived.

`SIGN_IN_SETTINGS_CHANGED` events record `person_token_max_days`, `service_account_token_max_days`
and `allow_no_expiry` in `before` and `after`, and `PAT_ISSUED` events record `expires_at`. The
answers of `GET` and `PATCH /api/v1/settings/sign-in` gain `default_token_days`, the three
settings and their bounds, a listed token `exceeds_policy`, a new token `expires_at`, and
`GET /api/v1/whoami` `expiring_tokens`.

### A deploy warns of a project file that looks like it holds a credential

Migration `0093` adds a column to the deploys and one to the project versions (both empty) and
the tables `stored_credentials` and `credential_texts`. From this release every deploy and dry run
checks its project files with gitleaks' rules and warns once per line that looks like a
credential, naming the file, the line and the rule; nothing is refused unless an environment says
`secrets_scan: block` in `lakana.yaml`. A file larger than 1 MiB is not checked, and the deploy
says so. Wherever Lakana shows a stored file or a text from one (Defined in, a project version's
SQL, `lakana.yaml` values and asset metadata, a table's description, a view's SQL), such a value
is shown as `••••`; the stored files stay as they were deployed. A line that is no credential is
excused with a `lakana: not-a-secret` comment or `secrets_scan: allow:`. See
[Keep credentials out of project files](../how-to/keep-credentials-out-of-project-files.md).
The patterns run on RE2, a new dependency of `lakana-core` (`google-re2`, BSD-3-Clause, with wheels
for Python 3.10 to 3.14).

The first start of the workers after the upgrade scans every project version deployed before,
once, in the background (the worker with the scheduler role, in its hourly sweep, five minutes at
a time until all are done; the versions environments run first, then the newest; two sweeps
that overlap split the versions). A version whose scan takes more than two minutes is recorded as
incomplete and the sweep moves on: what it found is kept and listed, but a credential in a file it
did not reach is not listed, and those files read `scan_incomplete`. Deploying the same commit
again scans that version in full; a new commit makes a new version and leaves it as it is.
Nothing is blocked. **Until a version is scanned, Lakana does not show its files' texts:** Defined in and
the project version say `not_scanned` ("Lakana has not yet checked this file for credentials"),
and the version's other texts are left out. Each line the scan finds is hidden from then on,
logged with the code `credential_stored`, and listed under **Needs your attention** on Home, for
everyone who may read its environment, with the file, the line and the commit, until someone who
may manage the environment marks it rotated (**I rotated it** on the row, which asks for a passkey
touch first, `lakana stored-credential rotated ID`, or the REST API; the audit log records it as
`CREDENTIAL_ROTATED`).
**Rotate each of those credentials:** it has been stored since that deploy. A version whose code archive
is gone from storage or damaged is recorded as unread: its findings are not known, but the texts
Lakana shows of it are checked all the same, from the database.

`lakana init` now writes `environments:` with `secrets_scan: block` for `prod`. A script that
appends its own `environments:` section to a `lakana.yaml` that `lakana init` made fails with
`duplicate key 'environments'`: add the environment's keys to the section that is there.

### The Status page shows the package cache's limit

Migration `0094` adds a nullable column to the workers, for the size above which a worker trims
uv's package cache; nothing has to be filled. Each worker fills it at its next measurement, until
then it shows as not reported (`null`). Settings › Status lists each worker's caches under
**Workers**, and the package cache against that limit. See
[The workers](../how-to/instance-health.md#the-workers).

### Feature tables

An asset can declare `kind: feature`: `key:` names the entity, and `time:` the column from which
each row's values hold (or `write: history` keeps its versions). `time:` may also be declared on a
fact. See [Feature tables](../reference/features.md).

- **Upgrade the server and every worker before you deploy a project that declares `kind: feature`
  or `time:`.** Such a project deploys manifest version 15, which a worker of an earlier release
  refuses. Every other project keeps its manifest version.
- The medallion default of `layers:` lists `feature` in gold's `kinds`; a project that pasted the
  earlier default keeps its own rules, and refuses `kind: feature` in gold until you add it.
- `write: history` is allowed for a feature table as well as a dimension; its refusal now reads
  "declare `kind: dimension` or `kind: feature`".
- **Training sets.** A Python asset can declare a training set (`lakana.training_set`). Its
  project deploys manifest version 15 and its tasks get task description version 5: upgrade the
  server and every worker first, and lock the project with the `lakana` of this release (an
  earlier `lakana` refuses the description and says which field). See
  [Training sets](../reference/features.md#training-sets) and
  [Build a training set](../how-to/build-a-training-set.md).

### Rename a name with a dot inside one part; queries of its tables are refused until then

No migration, and nothing to do unless Lakana names such a name. A namespace or table created
before dots in names were refused may still hold a dot inside one part, such as a namespace
`le.gacy`. A dotted name splits on every dot, so a query of `le.gacy.orders` read another table, or
none. Now:

- **The server starts as always** and lists every such name in one warning in its log, each with
  the command that renames it. An administrator sees each one under **Needs your attention** on
  Home as **Rename needed**, with its command. A name inside a namespace that is listed appears
  once that namespace is renamed.
- **A query or a preview of such a table is refused**, to anyone who may read it, with the cause
  and the command. Everything else works as before.
- **Rename it with the command,** such as `lakana ns rename --parts le.gacy --to le_gacy --env
  prod` or `lakana table rename --parts gold q1.v2 --to q1_v2 --env prod`. `--parts` names each
  part as its own argument. A namespace rename needs `MANAGE_ENVIRONMENT`; a table rename
  `DROP_TABLE` and `CREATE_TABLE`. The tables keep their grants, row filters, column masks and
  history, grants on a renamed namespace move to its new path, and a table dropped below it is
  restored there within its undo period. Then change the queries, views
  and project files that named the old name.

The two commands rename any namespace or table, not only these: `lakana ns rename gold.team --to
people` and `lakana table rename gold.people.orders --to sales_orders`, with
`client.namespaces.rename` and `client.tables.rename` in the SDK and
`POST /api/v1/environments/{env}/namespace-renames` and `…/table-renames` in the REST API. Each
rename is recorded, as the new audit events `NAMESPACE_RENAMED` and `TABLE_RENAMED`; a rename
through the Iceberg REST catalog records `TABLE_RENAMED` too. The dotted names stay what the
audit log, the lineage and the API store, so nothing already recorded changes. See
[A name with a dot inside one part](../how-to/organise-tables-in-namespaces.md#a-name-with-a-dot-inside-one-part).

### A history table can take a new column

Migration `0092` adds the table `history_waiting_fills`; nothing in it has to be filled. A history
asset whose `SELECT` returns a column its table lacks no longer fails with ``a history table keeps
its columns``: the run adds the column and fills it in place in the versions that are current,
without opening a version for it, and counts them as `versions_filled` in its `TABLE_WRITE` event
and in the REST answer and the SDK's `HistoryResult` (which also name `columns_added`). A version
whose key the `SELECT` lacks is filled when it comes back with a value; a NULL the `SELECT`
returns, then or later, is a value, and a later value there opens a version. Removing a column or
changing its type is still refused, now with ``a run may add a column, never remove one``. A worker
of an earlier release refuses such a run as before, so upgrade the workers with the server. A
downgrade below `0092` drops the record of the versions that wait: a table that already has the
added column keeps working, but each first value for a waiting key then opens a version instead
of filling it. See [Adding a column](../reference/history.md#adding-a-column).

### A row filter or column mask can compare a `timestamptz` column with a moment

No migration. A row filter or column mask may now compare a `timestamptz` column with a moment
written with its offset from UTC, `TIMESTAMPTZ '2026-01-01 00:00:00+00:00'`, and keeps the same rows
whatever time zone the host runs in, on an Iceberg table and a Parquet table; a CSV or JSON table,
whose timestamps the engine reads in the host's zone, refuses such a moment. Only that exact form is
accepted: a moment without an offset,
a zone name, `Z` or a space before the offset is refused when the policy is created. A date or
timestamp literal against a `timestamptz` column stays refused, so no existing filter changes; the
refusal now names the literal to write. See
[Filter rows](../how-to/filter-rows.md#an-expression-must-not-fail-on-any-stored-value).

### A SQL table asset can drop or retype a column with `evolve_schema: true`

No migration. A SQL asset that replaces its table (`materialize: table`, the default) may now say
`evolve_schema: true` in its header, as an append and a Python asset that replaces its table could
already. The first run after the deploy gives the table the columns its `SELECT` returns: a column
it no longer returns is removed, a column whose type changes without widening becomes a new
column. The table keeps its grants, row filters and column masks; a filter or mask on a removed or
retyped column refuses the reads it applies to until an administrator creates it again, and the run
names it for an administrator. A run of such an asset without the key now names it as the next
step, where it said to return the table's columns. `evolve_schema` on a view is refused with a
message of its own, and on a merge or history asset with
``` `evolve_schema` works with `write: replace` (the default) and `write: append` only ```. See
[Change a table's columns on purpose](../reference/asset-front-matter.md#change-a-tables-columns-on-purpose).

### Your own SQL errors show on a table with a row filter or column mask

No migration. When a query fails on a table with a row filter or column mask that applies to you,
the worker now binds your SQL again, without running it, against the columns you can see and with
no filter or mask applied. If your SQL fails there too, you get the database's own parser, binder
or catalog error, with its hint, as on any other table: a misspelt `regon` is answered with
`Referenced column "regon" not found` and the columns it may mean. If your SQL binds, the failure
came from a value or from a filter or mask, and you get the fixed message as before.

The fixed message also stays when Lakana cannot know your columns' types without reading: for a
query that reads a view, a CSV or JSON table, or a column whose mask is not type-checked (a mask
created before 0.16.0, or one on a struct, list or map column). A check's query of its rows keeps
its own message. Nothing runs and no data is read for the bind; it costs one more query process,
on a failed query only.

## Notes for 0.23.0

### An empty single sign-on setting counts as not set; a client without an issuer stops the start (breaking)

An empty `LAKANA_OIDC__` or `LAKANA_CI_OIDC__` setting (empty, or only spaces) now counts as not
set, as a missing line does. Compose passes an empty value for every `${VAR}` line whose variable
`.env` leaves empty, so such a line no longer stops the server: an empty
`LAKANA_OIDC__DISPLAY_NAME` shows the issuer's host name, an empty `LAKANA_CI_OIDC__ALGORITHMS`
means `RS256`.

A `LAKANA_OIDC__CLIENT_ID` or `LAKANA_OIDC__CLIENT_SECRET` without `LAKANA_OIDC__ISSUER` now stops
the server at start-up, naming the variable; earlier releases started with single sign-on off when
the variables were set directly (not through Compose). Before upgrading, either set the issuer, or,
to keep single sign-on off, remove the client id and the secret (or leave all three empty).

### What a project defines can be changed only in git (breaking)

A table, view or artifact that a deployed project builds is owned by its file in git. Every way in
now refuses to change that ownership by hand, with 409 and the file named (`Defined in
REPOSITORY/PATH`), through the CLI, REST, the SDK and the Iceberg REST catalog alike, and
break-glass does not get past it. These are refused:

- dropping a table or view a deployment builds (`lakana table delete`, with or without `--purge`),
  and dropping an artifact a deployment produces (`lakana artifact drop`);
- creating a table under a declared name: `lakana table create`, `create-external` and the Iceberg
  `createTable`;
- a person's data write (`PUT …/data`, `lakana load`) that would create a declared table;
- an Iceberg rename that moves a project-built table away or onto a declared name;
- a person's `lakana artifact upload` that would create a new artifact under a declared name;
- `lakana table undrop` of a table under a name now declared as a view or an artifact (or of a view
  under a name declared as a table or an artifact), and `--as` onto any declared name; an undrop under
  a name declared as the same kind still works;
- a person's `lakana sql --mode view` that creates a view under a declared name or replaces a
  project-built view.

A run still creates and replaces what its project declares, an external table or a table under an
artifact asset's name can still be dropped, and a table no deployment declares any more can still be
dropped.

The file is named only to a caller who may read the table (`READ_TABLE`); anyone else gets "A
deployed project defines this table; change it in git." and nothing more. The rule sits in core, so
no route or client skips it.

To migrate, pick one:

- Remove the asset in git and deploy, then drop the table from Orphans.
- Build the table again from git: `lakana table rebuild NAME --env ENV --reason "…"` drops it and
  queues the run of its asset in one step (see the next note).
- For a name you create by hand, choose another name, or remove it in git first.

A script that dropped a table and waited for the next run to create it switches to `lakana table
rebuild`. A script that restored a name with `undrop --as` onto a declared name picks another name.

### Rebuild a table from git

`lakana table rebuild NAME --env ENV --reason "…"` drops a table a deployed project builds, keeps it
restorable for the undo period, and queues a run of its asset, all in one transaction. It is also
`POST /api/v1/environments/{env}/namespaces/{path}/tables/{name}/rebuild` and
`client.tables.rebuild(environment, "namespace.table", reason=…)`. It needs `DROP_TABLE` on the table
and `RUN` on the environment, asks a browser for a passkey touch, and refuses while any run of
the project is active. A deploy that switches a table to `write: history` fails the table's precheck
until the table is built again (`HISTORY_COLUMN_MISSING`): deploy, then rebuild. See [Drop and
restore a table](../how-to/drop-and-restore-a-table.md).

### A label can be saved in its own language

A description save can now name the label's language apart from the description's:
`label_language` in the body of `PATCH …/tables/{name}` and `PUT …/columns/{column}/description`,
`label_language=` in `client.tables.describe`, and `--label-lang` on `lakana table describe`.
Without it a save works as before, both fields in `lang`. It needs a server of this release or
later: an older server ignores `label_language` and saves the label in `lang`, and the SDK and the
CLI then fail with `The server ignored label_language: it is older than this SDK, …`, so upgrade
the server before the CLI and the SDK if you use it. The web interface uses it: a label shown in
another language than the description is now saved, and reset by **Back to the text from Git**, in
the label's own language instead of the description's. A label saved before in the description's
language by mistake stays there; to remove only that label edit, send `{"label": null}` with
`?lang=TAG`, or call `client.tables.describe(env, NAME, label=None, lang=TAG)`. `TABLE_DESCRIBED` and
`COLUMN_DESCRIBED` gain `label_language` when the label was edited in another language. See
[Descriptions](../reference/descriptions.md#rest-routes).

### A browser asks for a passkey touch before a drop or an unrecoverable delete

A signed-in browser now asks for a passkey touch before it drops a table, drops an artifact, deletes
an artifact version, deletes a namespace, rebuilds a table, deletes an environment with purge
(`DELETE /api/v1/environments/{name}?purge=true`), or deletes the directories older releases left
behind (`POST /api/v1/environments/{name}/orphaned-locations/delete`, **Delete the old ones** under
Leftover directories). Deleting an environment without purge still asks for no touch: restore
undoes it; finding leftover directories asks for none either. A token, the CLI and the SDK are not
asked, so no script changes.

### Expiring tables, namespaces, artifacts and orphans come in pages (breaking)

These lists return at most 100 rows per request: expiring tables, namespaces, orphans and artifacts,
and the new list of an environment's dropped tables (`lakana table list --dropped` without a
namespace). A script that reads one request now reads only the
first page, as the lists of 0.16.0 did. Follow the cursor, which is the `X-Next-Cursor` header
(absent on the last page) or, for orphans and the dropped-tables list, `next_cursor` in the body; send it back as
`cursor`, with the same filters. In Python, `client.tables.iter_expiring`, `iter_dropped`,
`client.namespaces.iter`, `client.orphans.iter` and `client.artifacts.iter` follow it for you. The CLI
prints "More results" with the flag to continue.

New filters: `namespace` on expiring tables; `parent` and `depth=1` (direct children only; any other
depth is 422) on namespaces; `lakana table list --dropped` without a namespace lists the whole
environment. New fields: an orphan has `kind` and `exists`, an artifact has `keep_versions`, and
a table, view or artifact row has `defined_by` (`{repository, path}`) and `actions` (the actions
your rights allow; the server still decides each request).

The orphans list now includes dropped tables that can still be restored, with `exists: false`. Its
hidden count includes dropped tables you may not read.

### Needs your attention counts failures in a row and lists failed deploys

`GET /api/v1/home/attention` lists a new kind, `deploy_failed`: a repository whose newest finished
deploy or rollback in an environment you may read failed in the last 7 days (dry runs do not count).
Its `title` is the repository and its `ref` the deploy's id. Each row has two new fields: `count`,
how many times in a row the job, deploy or check failed in those 7 days (1 for every other kind),
and `since`, when the first of them ended (`null` when `count` is 1); `ref` and `at` are the
newest failure's. A client that handles every kind must accept `deploy_failed`. Home shows the
newest five rows and **Show all N** for the rest, in place. The route serves the web interface;
programs read the same facts from `GET /api/v1/runs/failed` and the deploys lists.

### An undeploy waits for a queued deploy or rollback

`lakana undeploy` (`DELETE /api/v1/environments/{env}/deployments/{repo}`) is now refused with 409
while a deploy or rollback of the repository is queued or running in that environment, as it
already was for a run. Before, the undeploy went through, and the queued deploy then deployed the
repository again without the identity its runs use. The message names the deploy (`Deploy ID of
'analytics' is queued in 'dev'; wait for it to finish before undeploying.`): a script that
undeploys right after queueing a deploy must wait for that deploy first. A dry run does not hold
an undeploy. The DELETE also takes an optional `expected_project_version_id` and refuses (409)
when the deployment points at another project version; the web interface's **Undeploy…** sends
the version its row showed, and a client that does not send it works as before
([Undeploy](../how-to/projects.md#undeploy)).

### A deploy names its commit's subject

Each deploy has a new field, `commit_subject`: the first line of the commit's message, cut to
200 characters, read by the worker when it fetches the commit; a rollback repeats the one its
target version was deployed with. Migration `0091` adds the column empty, so deploys from before
the upgrade have `null` there and show the commit's ID only, and so does a rollback to a version
that was only deployed before it. `lakana deploys list` has a `commit_subject` column after
`resolved_sha`, and the SDK's `Deploy` a `commit_subject` attribute. On the Deploys tab,
`current` now marks only the newest successful deploy or rollback of each repository, not every
row of the current version: after a rollback to an earlier version, only the rollback says
`current`.

### A paused schedule names who paused it

Each job has two new fields, `paused_by` and `paused_at`: the name of the principal that paused
its schedule and when. Lakana already stored both with every pause, so a schedule paused before
the upgrade shows them at once, with no migration. Everyone who may read the environment sees
the name, as they see who started a run and who asked for a deploy; `paused_by` is `null` once
that principal is deleted. `lakana job show` prints a line such as `Paused since 2026-11-16
14:20 UTC by ana.nowak.`, the SDK's `Job` has the two attributes (`None` from an older server),
and the web interface says it on the job's page and on hover over "paused" in **All jobs**.

### An audit event shows its stored type

Each audit event has a new field, `event_type_raw`: the type as stored, the same as `event_type`.
An event whose type the running release does not know, which a newer release wrote before you
went back, is listed with `event_type` `UNKNOWN` and that release's name in `event_type_raw`,
where older releases failed the whole list with a 500 ([Going back](#going-back)). The
`event_type` filter refuses `UNKNOWN` with a 422. A consumer that handles every event type must
accept `UNKNOWN`.

### New audit events

`NAMESPACE_CREATED`, `NAMESPACE_DROPPED` (with `revoked_grants`), `TABLE_CREATED` (an external table
registered), `ARTIFACT_UPLOAD_ABORTED` and `TABLE_REBUILT` are written now, in the transaction of
their change. A consumer of the audit log that handles every event type must accept them ([Export and
keep the audit log](../how-to/export-and-keep-the-audit-log.md)).

### Messages that name Rebuild

A refusal that told you to drop a table and wait for the next run now names the rebuild:
`HISTORY_COLUMN_MISSING` (no longer "and deploy again"), the refusal of a commit that would leave a
table with no current snapshot, and the history refusals (two open versions of a key, a surrogate key
shared, delete files from another writer, a table its first history run did not create). A script that matches those texts must change.
The refusals of a namespace delete now read "X still holds N tables." (or artifacts, or namespaces) and "X is not
empty; drop what it holds first.", not "Namespace X still contains tables.". The table of `lakana orphans`
has the new columns `kind` and `state` ("exists" or "dropped, restorable"): a script that reads it by
column should use `--output json`.

### A lock's files need a strong hash and an http URL (breaking)

A deploy, and every run of a deployed version, now refuses a `uv.lock` in which a file of a package
index has no SHA-256, SHA-384 or SHA-512 hash, or is named by a `file:` URL, another scheme or a
path, and one in which a package of the folder `wheelhouse` names a URL. `uv lock` writes a hash
for every file of an index that serves one, so a lock it wrote passes unless an index serves only
MD5 or no hash at all; a lock edited by hand may fail too. A task of a version deployed with such a
lock fails until you deploy again: run `uv lock`, commit the lock unchanged and deploy. For an index
that serves no SHA-256 hash, the message says what to do ([Python
assets](../reference/python-assets.md)).

### Files on a local storage root follow the umask

On a storage root that is a directory (`file://`), files written as a stream (artifact files, query
results) were always created `0600`. They now get `0666` less the process's umask, like every other
file Lakana writes there. **Under the common umask `022` new files are readable by every user of the
host.** Before you upgrade such an instance, run the server and the workers with `umask 027`
([A storage root on a local directory](../how-to/deploy-with-compose.md#a-storage-root-on-a-local-directory)).
Files written before keep their mode. Storage on S3 or SeaweedFS is not affected.

### A grant that already exists is refused (breaking)

Creating a grant identical to one that is in force (the same principal or group, the same role or
action, and the same instance, environment, namespace or table) used to make a second copy. It is
now refused with 409 and nothing is created, through `lakana grant create`, `client.grants.grant`
and `POST /api/v1/grants` alike; the message names the grant that exists, for example
`Principal 'tess' already holds ANALYST on environment 'dev' through grant 0b6f…; nothing was
created.` The SDK raises `lakana.errors.Conflict`. A script that creates the same grant on every
run must treat that answer as done, or check `lakana grant list` first. An access file is not
affected: it creates only the grants the instance does not have yet.

Migration `0080` keeps the oldest of each set of identical grants in force and revokes the other
copies, so everyone keeps exactly the access they had. Each revoked copy gets a `GRANT_REVOKED`
audit event without an actor, with `reason` `duplicate` and the id of the kept grant in
`kept_grant_id`. The migration then adds a unique index per grant kind, so the database refuses a
copy too. It runs with the other migrations, and nothing else has to be done. Going back drops the
indexes; the revoked copies stay revoked.

A table undrop or an environment restore leaves a grant it would bring back revoked when an
identical grant is in force, and its `TABLE_UNDROPPED` or `ENVIRONMENT_RESTORED` event lists it
under `skipped_grants`, each with the `id` of the grant left revoked and the `kept_grant_id` of
the one in force.

### Indexes on the artifact tables

Migration `0079` adds six indexes to `artifact_versions` and `artifact_uploads`, so deleting a
person, a run or a project version finds their artifact rows without reading the whole table. It
runs with the other migrations, and nothing else has to be done. Going back drops them.

### Every query run records where it came from

Migration `0081` adds an `origin` to every query run (`written`, `preview`, `check`, `write`,
`maintenance` or `task`), room for the size of its stored result and the position of its error,
and an index on the person who ran it and when it ended. A run that exists before the upgrade is
given its origin by the first of these rules that holds:

1. it previews a table: `preview`;
2. it shows the rows of a check result: `check`;
3. it maintains a table: `maintenance`;
4. a pipeline task ran it: `task`;
5. it is a SQL write: `write`;
6. otherwise: `written`.

A check run of a task from before the upgrade is therefore `task`; only new ones say `check`. The
size and position of an old run stay empty. A run that a server or worker of the previous
release records while the upgrade is under way is recorded as `written`. The migration gives the
old runs their origin in one statement over every row of `query_runs`, which locks that table
while it runs: on a large table, upgrade at a quiet time. It runs with the others, and nothing
else has to be done. Going back drops the new columns and the index.

### Query results as files: upgrade the server first

The server now writes a result as CSV or a spreadsheet, and the CLI asks it for one:

- **A new CLI needs a new server for CSV and xlsx.** `lakana query result`, `lakana sql` and
  `lakana check rows` with `--format csv` or `--format xlsx` (or `--out` ending in `.csv` or
  `.xlsx`) fetch the file the server makes. A server of the previous release answers them with
  422, where the previous CLI wrote the CSV itself. Upgrade the server before the CLI.
- **The CSV is written differently.** Every text value and every column name is in double
  quotes, a nested value (a list, a struct, a map) is its JSON text, and binary is `\x` and
  two hex digits per byte. `--format csv` without `--out` prints the CSV, not a table.
- **`origin` and `since` need a new server.** `client.queries.list` and `list_page` with `origin=`
  or `since=` send filters that a server of the previous release does not know: it ignores them
  and lists every row it would list without them.
- **The lists across environments need a new server.** `GET /api/v1/queries` (behind
  `client.queries.list_all`, `iter_all` and `lakana query list --all-environments`) and
  `GET /api/v1/queries/environments` (behind `client.queries.environments`) are new. A server of
  the previous release answers them with a bare `404 Not Found`; the SDK and the CLI turn that
  into `NotFound` saying the server is older than the package, and that you can upgrade it or
  list one environment with `lakana query list --env ENV`.
- **An Arrow result has no `Content-Length`.** `GET …/queries/{id}/result` streams the stored
  file and names its size in `X-Result-Arrow-Bytes` when the run recorded it. A client that
  read `Content-Length` reads that header instead.

### `grant list` shows one `access` column

The table of `lakana grant list` has one column, `access`, with the grant's role or its single
action, instead of the two columns `role` and `action`. A script that reads the table must read
`access`; `--output json` is unchanged and still has `role` and `action`.

### A new secret's name follows the rule of the names that refer to it

`lakana secret create` (and `POST .../secrets`) now refuses a name with a space, a control
character, `:`, a lone surrogate or a bidirectional control character, or longer than 255
characters: the rule a package index, a repository and a deploy key already apply to the secret they
name. A secret created before keeps its name and keeps working.

### Lineage of tables in deep namespaces

Lineage recorded before this release for a table in a namespace three or more levels deep keeps
the cut name (`bronze.raw.orders` for `bronze.raw.eu.orders`); only new runs record the full name.

### Indexes for the descending sorts of the table list

Migration `0078` adds six indexes to the `tables` table, one for each sort of the table list by
rows, size, last write, last read, health or creation, in the descending order with tables that
have no value last. It runs with the other migrations, and nothing else has to be done. On
PostgreSQL a descending page then reads an index instead of sorting every table. Going back drops
them.

### The table list's namespace filter counts letter case on SQLite

`namespace` (`--under` of `lakana table list`) now treats `Gold` and `gold` as different on SQLite
(local mode) too, as it always did on PostgreSQL. A script that relied on SQLite matching another
case must use the namespace's exact name.

### Upgrade the CLI together with the server

- An older CLI shows the jobs and connections of a start asset as `start` and other leaves as
  `join` in the lineage and neighbours output. Upgrade the CLI together with the server.

### Table properties named `lakana.*` are Lakana's own (breaking)

An Iceberg client may no longer set or remove a table property whose name starts with `lakana.`,
neither when it creates a table nor in a commit. Lakana keeps its own facts there, such as the key
of a history table (`lakana.history-key`), and a client that changed one could make a history
table forget its key. The refusal names the property, for example `The table property
lakana.history-key is reserved for Lakana: an Iceberg commit may not set or remove a lakana.*
property. Leave it out of the commit.` (422 from the REST API).

Earlier releases accepted such properties. A client or script that sets one of its own under
`lakana.` must use another prefix, for example `team.` or the name of your company. Properties a
table already has are not touched: a commit that leaves them alone works as before.

### Invisible characters in new table, namespace and column names are refused (breaking)

A new namespace, table, view, artifact or column name may no longer hold a control character, a format
character (Unicode category `Cf`: a bidirectional control such as U+202E, a zero-width space, a
soft hyphen) or the line or paragraph separator (U+2028, U+2029). Such a character is invisible
or reorders the text around it, so the name could look like another table's. The rule applies
wherever a name is created: `lakana table create`, the REST API, an Iceberg client, a view, a
rename or undrop target, a deploy or load that creates a table or adds a column, and an external
table, whose column names come from its files (`lakana table create-external`). The refusal
names the character and its position, for example `Table name 'orders\u202e' holds U+202E at
character 7, … Choose a name without it`.

Earlier releases accepted such names, so a client, script, project or load that still creates one
now fails where it worked before (422 from the REST API, a refused commit from an Iceberg client, a
failed task for a deploy or load whose query returns such a column name). To migrate, choose a name
without the character: retype it with visible characters (letters, digits, `_`), rename the column
in the query that produces it with an alias (`… AS order_id`), or clean the header of the file an external
table reads.

Existing names are not touched: they stay readable and writable, a schema change or redeploy may
keep a column it already has, and an Iceberg client's rename (`rename_table`) moves a table to a
plain name. The web interface shows each such character in a name as a visible mark with its code
point, such as `U+202E`, in the Catalog, on the table and artifact pages and in their dialogs. To find them, search the JSON output of `lakana --output json table list` (and of
`lakana --output json table get NAME` for columns) for these characters, for example with
`grep -nP '[\x{00AD}\x{200B}-\x{200F}\x{202A}-\x{202E}\x{2028}\x{2029}\x{2060}-\x{206F}\x{FEFF}]|\\u00[0-9a-f]{2}'`
in a UTF-8 locale.

### A space at the start or end of a new name is refused (breaking)

A new namespace, table, view, artifact or column name may no longer start or end with a space
(any Unicode space, such as a no-break space). `" gold"` and `"orders "` look like `gold` and
`orders` in every list, and are almost always a typing mistake. The rule applies wherever the
invisible characters above are refused, and the refusal says what to use instead, for example
`Table name 'orders ' ends with a space, so it would look like 'orders' in every list but be a
different name. Use 'orders' instead, or another name without a space at either end.` A column
name of only spaces is refused with `Column name '  ' is only spaces, so it would look empty in
every list. Name it with visible characters, such as letters, digits and '_'.` A space inside a
name stays allowed.

Earlier releases accepted such names (422 from the REST API now). The web interface sent a new
namespace's path and an undrop's new name without their outer spaces; it now sends them as typed,
so it and the CLI create the same names and refuse the same ones with the same sentence. Existing
names are not touched: they stay readable and writable, and can be renamed or dropped.

### New table names hold only letters, digits, `_`, `-` and spaces (breaking)

A new namespace, table or view name may now hold only letters of any script, decimal digits, `_`,
`-` and the plain space (inside the name, as before), with the accents and vowel signs that belong
to its letters. A symbol or punctuation mark such as `$`, `#` or `(` is refused, for example
`Table name 'price$' holds U+0024 at character 6, which is neither a letter nor a decimal digit. A
new namespace, table or view name may hold only letters, decimal digits, '_', '-' and the plain
space.` So is a letter, accent or digit that Unicode lists as looking like `.`, `/`, `\` or `:`,
such as the Lisu tone letter U+A4F8 or the Arabic-Indic zero U+0660 (both look like `.`, so a
name with one would read as two), the Japanese `ノ` (`/`) and the Devanagari visarga (`:`).
Letters that look like other punctuation, such as `ð`, `ʔ` or `ʼ`, stay allowed. Column names keep their symbols: `count(*)` and `price ($)` work as before.

Every new name, a column's included, must also be in Unicode NFC, the composed spelling: `cafe`
followed by U+0301 COMBINING ACUTE ACCENT looks like `café` but is another name, and the refusal
names the spelling to use (`… Use 'caf\xe9' instead.`). Refused in every new name too, each with
a sentence that says what to do: a character drawn as nothing (the combining grapheme joiner
U+034F, the variation selectors, the Hangul fillers such as U+3164, the braille blank U+2800), a
space other than the plain one (such as the no-break space U+00A0), an unassigned or private-use
code point, an accent with no letter before it, the same accent twice in a row, and more than four
accents on one letter.

Earlier releases accepted such names (422 from the REST API now, a refused commit from an Iceberg
client, a failed load). A project's deploy now refuses an asset whose new table or namespace name
breaks the rule, with the same sentence, for example for `assets/gold/price$.sql`; rename the file.
Existing names are not touched: they stay readable and writable, can be renamed or dropped, and an
asset whose table exists keeps deploying. A rebuild of such a table works: a table re-created
under the name of a dropped one the catalog still holds (during the undo period) keeps its name and
columns. A view or external table with such a name, or any such table when the undo period is 0
days, cannot be rebuilt under it: the rebuild says so before dropping anything; rename the asset's
file in git and deploy. The web interface now marks these characters as `U+XXXX` in names (the
Catalog, the table pages, the result grid's columns, the editor's completions); descriptions,
labels and other free text show them as they are. Repository, group, token, secret, package index
and artifact names are not judged by this rule.

### The same name rules for repositories, groups, tokens, secrets, package indexes, principals and passkeys (breaking)

The two rules above now hold for more of the names you choose. A new repository, group, package
index, secret or personal access token name may no longer hold a control or format character
(such as U+202E, a zero-width space or a soft hyphen) or a line or paragraph separator, nor start
or end with a space (any Unicode space). A repository named `analy\u202etics` would show as
another repository in `lakana repo list`, on Home and in the jobs and runs of every environment
that deploys it. The refusal uses the same sentences, for example `Repository name 'analy\u202etics'
holds U+202E at character 6, … Choose a name without it` or `Group name 'engineers ' ends with a
space, so it would look like 'engineers' in every list but be a different name. Use 'engineers'
instead, …`.

- **Repository** (`lakana repo add`, `POST /api/v1/repositories`, **Connect a repository** in
  Settings → Repositories) and **package index** (`lakana index add`,
  `POST /api/v1/package-indexes`): both rules.
- **Group** (`lakana group create`, `POST /api/v1/groups`): both rules. A group an access file
  creates already met them.
- **Personal access token** (`lakana token issue`, `POST /api/v1/principals/{name}/tokens`): both
  rules for the token's name.
- **Secret** (`lakana secret create`, `POST /api/v1/environments/{environment_name}/secrets`):
  its name already refused an ASCII space, control characters and bidirectional controls; now
  every other format character and any other Unicode space at either end are refused too.
- **Principal** (`lakana principal create`, `POST /api/v1/principals`): control and format
  characters were refused already; the line and paragraph separators and a space at either end
  are now too, as an invite already did.
- **Passkey** names now refuse the line and paragraph separators too, next to control characters.

Environment and connection names already met both rules: an environment name must be printable
without a blank at either end, and a connection name is lower-case letters, digits and `-`. A job
name in `lakana.yaml` already refused the hidden characters at deploy; for a space at either end,
see [A job name with a space at either end](#a-job-name-with-a-space-at-either-end-breaking).

Earlier releases accepted such names, so a script that still creates one now gets 422 where it
worked before; choose a name without the character or the outer space. Existing names are not
touched: such a repository, group, package index, secret or token stays readable, can be
changed and can be deleted or revoked as before. To find one, search the JSON output of the list
commands (`lakana --output json repo list`, `group list`, `token list NAME`) with the `grep`
above.

### A job name with a space at either end (breaking)

A job name in `lakana.yaml` may no longer start or end with a space (any Unicode space), unless
the environment's current deployed version of that repository's project already has a job of
exactly that name. The deploy compares the names with that version only, so a job deployed in
another environment or by another repository does not excuse the name, and after a rollback to a
version without the job, or a deploy that dropped it, the name counts as new and is refused. The
refusal uses the sentence of the other names, for example `lakana.yaml:3: Job name 'daily ' ends
with a space, so it would look like 'daily' in every list but be a different name. Use 'daily'
instead, or another name without a space at either end.`

A project that has such a job keeps deploying where it is deployed, so nothing fails at the
upgrade, and a failed deploy leaves the exception as it was. To end the exception, rename the job
in git (`daily ` to `daily`); a renamed job is a new name, so a new name with a space is refused.
The first deploy of such a project to another environment, such as a new staging environment, is
refused until the job is renamed. To find the jobs, run this in the project; it needs only
Python 3 and prints the line and name of every key written as `"name":`, `'name':` or bare that
starts or ends with a space, no-break spaces included:

<!-- source: docs/examples/find-outer-space-job-names.sh#find -->
```bash
python3 - <<'PY'
import re

key = re.compile(r"""[ \t]+(?:"([^"]*)"|'([^']*)'|([^ \t:#][^:#]*)):\s*(?:#.*)?$""")
for number, line in enumerate(open("lakana.yaml", encoding="utf-8"), 1):
    found = key.match(line.rstrip("\n"))
    name = next((g for g in found.groups() if g is not None), "") if found else ""
    if name and (name[0].isspace() or name[-1].isspace()):
        print(number, repr(name))
PY
```

### Control characters in asset files are refused (breaking)

A deploy now refuses an asset file that contains a control character (NUL, a C0 control other
than tab and line feed, DEL, or a C1 control). The error names the file and the line, for
example `assets/silver/a.sql:12: control character U+001B on line 12; remove it`. Find them
before you upgrade:

<!-- source: docs/examples/find-control-characters.sh#find -->
```bash
find assets -type f \( -iname '*.sql' -o -iname '*.py' \) -exec perl -CSDA -e '
  while (<<>>) {
    if (/[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]|\r(?!\n)/) {
      my $code = ord $&;
      (my $name = $ARGV) =~ s/([\x00-\x1f\x7f-\x9f])/sprintf "\\x%02x", ord $1/ge;
      printf "%s:%d: control character U+%04X\n", $name, $., $code;
    }
    close ARGV if eof;
  }' {} +
```

It looks only at `.sql` and `.py` files, the ones a deploy reads. It prints one line for each
place a deploy would refuse, and nothing when the folder is clean; it needs only `find` and
`perl` 5.22 or later, which Linux and macOS ship; a file name with a control character is
printed with `\x..` escapes. A dry run (`lakana deploy --dry-run`) shows the refusal only on a
server that already has this rule, so run the command above before you upgrade.

### $Format placeholders are no longer expanded (breaking)

A deploy no longer expands `$Format:…$` placeholders: an `export-subst` attribute in
`.gitattributes` is ignored, so a file that used one to write the commit into its own text now
deploys the placeholder itself. The other attributes that change a file on checkout (`ident`,
`eol` and `working-tree-encoding`) still apply, as before. Read the deployed commit from
Lakana instead: `lakana deployments` lists it for each repository, and `lakana table definition`
shows the commit that defines a table. To find such placeholders, run `git grep -n '\$Format:'`
in the repository. `export-ignore` still leaves a file out of a deploy, as before.

### A project version shows SQL only under the rules of a table's file (breaking)

`lakana project-version show` (`GET /api/v1/environments/{env}/project-versions/{id}`) now shows
an asset's or a check's `sql` and `normalized_sql` only to a reader who would be shown the file
by `lakana table definition --show`: no row filter or column mask on any table the file uses, no
read of a path or a connection, no view among those tables (for a check, not even the table it
checks), and, for an asset, a file Lakana recorded at deploy
([Who may read the file](../how-to/see-where-a-table-is-defined.md#who-may-read-the-file)). Each
asset and check now carries `content_reason` (`restricted`, `not_recorded` or `null`) and
`content_message`, and each file shown is recorded in the audit log as `SOURCE_VIEWED`. In a version
deployed before you upgrade to this release, no asset's SQL is shown to anyone (`not_recorded`)
until you deploy a new commit, or read the file in your git host; its checks' SQL follows the rules
above. A script that reads `sql` from a project version
should handle its absence and print `content_message`.

### A view's SQL is shown only under the rules of a table's file (breaking)

`lakana table get` on a view (`GET /api/v1/environments/{env}/namespaces/{path}/tables/{name}`, the
table list `GET …/tables` and the two routes that set a description, which answer with the table)
now shows the view's `sql` only to a reader who would be shown the file by
`lakana table definition --show`: who may read the environment and every table the view reads, none
of them a view or a file, with no row filter or column mask on any of them
([The same rules for a view's SQL](../how-to/see-where-a-table-is-defined.md#the-same-rules-for-a-views-sql)).
Before, reading every referenced table was enough. A withheld view has no `sql` but
`content_reason` (`restricted`) and `content_message`, and its references stay. Each shown text is
recorded in the audit log as `SOURCE_VIEWED` with `view_sql_sha256`; if that row cannot be
written, the request answers 503 and shows nothing. A script that reads a view's `sql` should
handle its absence and print `content_message`; give its principal `READ_ENVIRONMENT` if it needs
the text and no policy applies to it.

### The query of a check's rows no longer holds the check's SQL

The query `lakana check rows` queues now stores the line `-- The rows of check NAME. Its SQL is
read by the worker and not shown here.` as its text, and the worker reads the check's SQL itself.
The `QUERY_COMPLETED` event of such a query in the audit log shows that line, and a failure of the database is reported with a fixed sentence instead of its text, which
could quote the SQL ([The rows of a check](../reference/checks.md#the-rows-of-a-check)). The rows,
and the row filters and column masks applied to them, are as before. Read a check's SQL in its file
or with `lakana project-version show`.

### Project files are recorded at deploy

Migration `0077` adds two tables, which hold the files of each deployed project version; it runs
with the other migrations, and nothing else has to be done. A table's "Defined in" answers
`not_recorded` for a project until its next deploy.

### Azure's WireServer and two more cloud service addresses are never reached

Lakana now refuses `168.63.129.16` (Azure's WireServer, which hands a virtual machine its
extension settings), `192.0.0.192` (the metadata address of Oracle Compute Classic and Cloud@Customer) and `fd20:ce::254`
(Google Cloud's metadata service over IPv6), like `169.254.169.254`: in webhooks, even for a
host in `LAKANA_WEBHOOK__ALLOW_HOSTS`, in the CI OIDC key fetch, in deploys and repository
checks, and through the `egress` proxy for builds, tasks and connection tests. The proxy and
the relays now also refuse these addresses and `169.254.169.254` inside a 6to4 or Teredo IPv6
address, as the rest of Lakana already did. Nothing has to be done: none of them is a valid
destination, and a webhook or a connection that names one is refused the way one that names
`169.254.169.254` is.

### A proxy is trusted for client addresses only when you list it

- A proxy on the same host is no longer trusted for `X-Forwarded-For` by default: set
  `LAKANA_TRUSTED_PROXIES` to its address, or audit peers and rate-limit keys show the proxy.
  Before, the server believed `X-Forwarded-For` and `X-Forwarded-Proto` from `127.0.0.1`
  (uvicorn's own default). Now it believes them only from the addresses or networks in
  `LAKANA_TRUSTED_PROXIES`, as a JSON list such as `["127.0.0.1"]` or `["10.1.0.0/16"]`
  ([settings](../reference/settings.md)).
- With the web interface on (`LAKANA_UI__ENABLED=true`), a browser must reach it at its public
  address (`LAKANA_UI__PUBLIC_URL`, `http://localhost:<port>` by default) or a name in
  `LAKANA_UI__ALLOWED_HOSTS`; any other `Host` is answered 421. A reverse proxy in front of the
  interface must pass the browser's `Host` header through (nginx: `proxy_set_header Host $http_host;`).
  Engines, CI and workers that call the API with a token are not affected.

### Principal names and the operator's token

- `POST /api/v1/principals` (and `lakana principal create`, and the service accounts of an access
  file) now refuses a name that differs only in letter case from an existing principal, a name
  an open invite reserves, and a name with a control or invisible format character. The 409 or
  422 names the clash; choose another name. This holds with the interface off as well.
- The upgrade marks the server operator's token, the one that issues the setup link and recovers
  administrators: the unrevoked token named `bootstrap` of the principal
  `LAKANA_BOOTSTRAP_ADMIN` names. If you set a name of your own and run `migrate` separately,
  give it the same `LAKANA_BOOTSTRAP_ADMIN` as the server before you upgrade (the bundle and
  `lakana server start --local` use the default name and need nothing). Otherwise no token is
  marked: the bootstrap token keeps its administrator rights, but `lakana sign-in setup-link`
  answers that it is not the operator's.
- A setup link still open when you upgrade stops working: it was issued before links recorded
  their token, so it is refused as `operator_token_not_recorded`. Run `lakana sign-in setup-link`
  again with the current token.
- The mark goes by that name, so a token an administrator issued for that principal with the
  name `bootstrap` before this release is marked too and gets the operator's powers. Check with
  `lakana token list <bootstrap admin>` after upgrading and revoke any `bootstrap` token you do
  not recognise as the one the server wrote.

### The instance status and the workers' memory

- Migration `0071` adds three empty columns to `workers`: the memory a worker last reported, its
  limit then, and when. Each worker of this release reports its memory with its heartbeat; a
  worker of an earlier release reports none, and `lakana status` then says the memory limit is
  unknown until it is upgraded.
- `lakana status` (`GET /api/v1/status`, `client.status()`) is new: `Healthy`, `Degraded` or
  `Down` with the reason, and for an administrator the busy task slots, the workers' memory and
  the workers ([What the status says](../how-to/instance-health.md#what-the-status-says)).
  It exits 12 when the instance is `Down`. `lakana worker list` has a new column `memory`, and
  shows a lost worker that a restart on its host replaced as `lost (replaced)`.

### What the web interface remembers per person

- Migration `0072` adds two empty tables: `interface_states` (whether a person saw the tour, hid
  Get started, and the last update note they saw) and `recent_opens` (what they opened
  recently). Nobody has a row after the upgrade, so every existing person is shown the tour once
  on their next sign-in, sees Get started, and gets no update note for this release.
- `GET /api/v1/whoami` has a new field `may_deploy`: whether you may deploy in at least one
  environment.
- `GET /api/v1/whoami`'s `admin` and `may_deploy` follow the credential: a task token or a CI
  token answers `admin: false` even when its principal holds `ADMIN` on the instance, since it
  can use no administrator route. A script that decides from `admin` whether to offer an
  administrator's action should ask with a personal token.

### Profile pictures, repository checks and deploy keys

- Migration `0073` adds an empty table `profile_pictures`: every existing person is shown with
  their initials until they set a picture. A downgrade drops the table and every picture in it.
- Migration `0074` adds an empty table `repository_probes` (the host-key and access checks a
  worker runs, kept for a day) and two nullable columns to `secrets`, `generated_for` and
  `public_key`, empty on every existing secret. A downgrade drops all three: pending and
  finished checks are gone, and a deploy key Lakana made becomes an ordinary secret bound to its
  repository. Its private key stays and deploys keep working, but its public half is no longer
  shown, and it can then be rotated and bound by hand.
- `lakana-core` has a new dependency, Pillow (HPND licence), which reads and re-encodes uploaded
  pictures. An installation from the published packages or images gets it with the upgrade; a
  hand-built environment needs `uv sync` (or `pip install`) again.
- New fields in REST answers: `picture` (the etag of a person's picture, or `null`) in
  `GET /api/v1/whoami` and in each principal of `GET /api/v1/principals` and each member of
  `GET /api/v1/groups/{name}/members`, and `deploy_keys` (the
  public key Lakana made in each environment) in each repository of `GET /api/v1/repositories`.
  A client that rejects unknown fields must accept them.
- New commands: `lakana repo host-keys URL` (a worker fetches the host's SSH keys for you to
  compare), `lakana repo test NAME --env ENV` (a worker reads the repository with that
  environment's credential) and `lakana repo deploy-key NAME` (Lakana makes a deploy key per
  environment) ([Connect a repository](../how-to/connect-a-repository.md)).
- **Upgrade every worker that takes pipeline work before you use Connect a repository,
  `lakana repo host-keys` or `lakana repo test`.** The checks run only on workers of this
  release. With an older worker running, a check is accepted but nothing takes it, and after two
  minutes it ends `no_worker` with "No worker answered within two minutes", although a worker is
  running: it is only too old.

### The Compose bundle's web interface settings

- A new bundle's `.env` has two more keys, which `compose.yaml` passes to `server`:
  `LAKANA_UI__ENABLED` (`false` unless `lakana bundle init --ui`) and `LAKANA_UI__PUBLIC_URL`, the
  address people open the interface at (`--public-url` when its host is a name, otherwise
  `http://localhost:<LAKANA_PORT>`) ([The `.env` file](../reference/compose-bundle.md#the-env-file)).
- An existing bundle needs no change: with this release's `compose.yaml` and an `.env` without
  the keys, the interface stays off. To turn it on, replace `compose.yaml`, add
  `LAKANA_UI__ENABLED=true` and `LAKANA_UI__PUBLIC_URL=https://<the DNS name people open>` to
  `.env`, run `docker compose up -d --wait` and then `lakana sign-in setup-link`
  ([Sign in to the web interface](../how-to/deploy-with-compose.md#sign-in-to-the-web-interface)).
- `lakana server start --local` sets `LAKANA_UI__PUBLIC_URL` itself, to
  `http://localhost:<port>`: a value in your shell (for example from a bundle's `.env`) is ignored
  with one line saying so.

### Table sizes are measured again after the upgrade

- Migration `0075` adds each table's rows, last write, last read and health in one word to
  `tables`, for the new table list, and marks the size of every managed table as not yet
  measured. Until the worker's hourly sweep has measured a table again (up to 200 per sweep),
  `lakana env usage` counts it as `unmeasured` and its total ends with `+`
  ([Disk use](../how-to/instance-health.md#disk-use)). The sweeps fill the
  figures in by themselves: nothing has to be done.

### Query runs record a table preview and the masks they applied

- Migration `0076` adds two columns to `query_runs`: the table a preview was asked for, and the
  column masks the worker applied when it ran the query. Both start empty. Nothing has to be
  done: the upgrade runs with the others.
- Runs from before the upgrade show masks as "not recorded" (`masked_columns` is `null` in the
  result page), which is different from "no column was masked" (an empty list). Only runs after
  the upgrade record the masks ([Preview a table](../how-to/preview-a-table.md)).

### Task images ship no pip, setuptools or wheel

The task images (`lakana-task:<version>-py3.11` to `-py3.14`) no longer contain the base image's
`pip`, nor `setuptools` and `wheel` (only the Python 3.11 image had those two). Their bundled copies
lagged security fixes, and nothing in the image uses them: the environment of a Python asset is
built by uv from the project's lock. A task that calls the system `pip` (for example `pip install`
at run time) now fails. Declare every package the task needs in `[project] dependencies`, run
`uv lock` and deploy ([Dependencies](../reference/python-assets.md#dependencies)). Pull the task
images of the new version together with the others.

### `SORT BY` is refused (breaking)

Lakana reads SQL with a newer sqlglot, which no longer reads `SORT BY`. The older one accepted it
and ran the query with the clause dropped, so the rows came back unsorted. A query, a SQL asset or a
check that holds `SORT BY` is now refused with "SORT BY is not supported; use ORDER BY.": write
`ORDER BY` instead. A view created before the upgrade whose SQL holds `SORT BY` can no longer be
read: a query over it fails with "View 'gold.v' could not be read. Ask its owner to recreate it."
Its owner creates the view again with `ORDER BY` in place of `SORT BY`
([SQL in queries](../reference/sql-in-queries.md#table-t-and-sort-by)).

### Runs and deploys of every environment, and the failed runs

- Three routes are new: `GET /api/v1/runs` and `GET /api/v1/deploys` list the runs and the
  deploys of every environment you may read with one cursor, and `GET /api/v1/runs/failed` lists
  the jobs whose newest finished run of the last 7 days failed, with the first failed task and
  why. An environment you may not read is left out; it is never a `403`. The runs lists, as
  before, need `READ_ENVIRONMENT`: everyone who may read the environment sees its runs.
- Needs your attention on Home now lists failed runs to everyone who may read the environment,
  not only to administrators, by the same rule as `GET /api/v1/runs/failed`.
- A run carries `total_tasks` and `ended_tasks`, also in lists. In the SDK, `Runs.list_all`,
  `Runs.iter_all`, `Runs.failed` and `Deploys.list_all` are new; in the CLI,
  `lakana runs list --all-environments`, `lakana runs failed` and
  `lakana deploys list --all-environments` ([Find a run](../how-to/find-a-run.md)). A newer
  package against an older server says that the server has no such route.
- Migration `0084` adds three indexes: `ix_runs_created_at_id` and `ix_runs_finished_at` on
  `runs`, and `ix_deploy_runs_created_at_id` on `deploy_runs`. They serve the runs and deploys
  lists across environments and the failed-runs list. On a large Postgres `runs` table the
  index build blocks writes to the table while it runs. Nothing has to be done: the upgrade runs
  with the others.

### Bootstrap recovery audits each personal token it revokes

- When start-up restores the first administrator, every earlier personal token of the bootstrap
  principal is revoked with its own `PAT_REVOKED` event, whose detail has `source`
  `bootstrap_recovery`. Before, the revocation was not recorded. Earlier recoveries stay as they
  were in the audit log. Nothing has to be done.

### A task token ends with the personal token that minted it (breaking)

- A task token minted with `lakana task-token mint` now works only while the personal token it
  was minted with does. Revoking that personal token also revokes its task tokens, each with a
  `TASK_TOKEN_REVOKED` event whose `reason` is `pat_revoked`. Once the personal token expires, or
  its owner is deactivated, its task tokens get `401`. A script that minted task tokens and then
  revoked or let expire the personal token it used must keep that personal token alive for as long
  as the task tokens are needed.
- `TASK_TOKEN_MINTED` and these `TASK_TOKEN_REVOKED` events carry the personal token's key id as
  `pat_key_id`.
- Migration `0085` adds the column `source_pat_id` to `task_tokens`. A task token minted before
  the upgrade has none, and lasts until its own expiry, as before. `lakana task-token list` shows
  them. Nothing has to be done: the upgrade runs with the others.
- Going back first revokes every live task token whose personal token no longer works (`reason`
  `pat_ended`). The link of every other task token is lost with the column: after the downgrade,
  such a token again lasts until its own expiry, even if its personal token is revoked later.

### A secret shows when it was last rotated

- Migration `0086` adds the column `rotated_at` to `secrets`. Every rotation sets it (`lakana
  secret rotate`, `PATCH /api/v1/environments/{env}/secrets/{name}`, and a connection's new
  password). `SecretOut`, the SDK's `Secret` and `lakana secret list` show it as `rotated_at`.
- It starts empty for every secret: a rotation before the upgrade recorded no time. The audit
  log's `SECRET_ROTATED` events remain the record of those. Nothing has to be done: the upgrade
  runs with the others.

### Sign-in through an identity provider can be configured

- Migration `0087` adds the columns `oidc_issuer`, `oidc_subject`, `oidc_email`, `oidc_name` and
  `last_provider_sign_in_at` to `principals`, and the table `oidc_flows`. Every existing person
  starts unlinked, and sign-in works as before. OIDC sign-in stays off until `LAKANA_OIDC__ISSUER`
  is set. Nothing has to be done: the upgrade runs with the others.
- Going back drops the columns: **every person linked to the identity provider is unlinked**, and
  after a new upgrade each of them has to be linked again. Sign-in flows open during the
  downgrade are lost; their people start the sign-in again.
- People link their identity through an invite, from their profile or with a recovery link; an
  administrator unlinks them with `lakana principal unlink-provider`, which also withdraws their
  open sign-in links. A linked person signs in only through the provider: their passkeys stop
  signing them in (they stay stored), and their
  personal API tokens work only within 30 days of their last provider sign-in (`lakana sign-in
  settings --token-window-days`, 1 to 365). Unlinking someone, by an administrator or by the
  server operator's recovery link, revokes their personal tokens. Nothing changes for anyone who
  is not linked.
- While any administrator is linked, at least one administrator who signs in with a passkey at
  this address must remain: linking the last one, deactivating them, taking their ADMIN role away
  or deleting their last passkey answers 409 and says so, and so does giving the ADMIN role to a
  linked person (directly, through a group or in an access file) when no such administrator is
  left. A task token minted with a linked person's own token, and a local sign-in's session, end
  with that person's token window.
- Changing the public address (`LAKANA_UI__PUBLIC_URL`) while people are linked: passkeys made for
  the old address no longer count as a way in, as they no longer sign in. The server's start-up log
  says how many administrators can still sign in with a passkey; at none, issue one a recovery
  link with the bootstrap token (`lakana recovery create NAME`) and have them register a passkey at
  the new address. Run every server of one database with the same public address.
- Changing `LAKANA_OIDC__ISSUER`, or removing it, unlinks everyone linked to the old issuer until
  they link again: their passkeys sign them in again and they link to the new provider from their
  profile (someone without a passkey needs a recovery link). Their personal API tokens keep the
  token window and stop at its end unless they link again. With OIDC sign-in off there is nothing
  to link to: to let someone use tokens again, an administrator unlinks them (`lakana principal
  unlink-provider NAME`, or **Unlink** on their page, which shows the link as no longer
  configured). That deletes their passkeys and revokes their tokens, so they come back with a
  recovery link, add a passkey and create new tokens, which have no window; a sole administrator
  is unlinked by the server operator with the bootstrap token. **Deactivate in
  Lakana (`lakana principal deactivate NAME`) anyone who left at the old provider**: their passkeys
  sign them in again. The links are kept, not deleted: setting the old issuer back counts them
  again. The server records its issuer at every start (the instance setting `sign_in.oidc_issuer`,
  no migration) and writes one `SIGN_IN_SETTINGS_CHANGED` event with `detail.source` `start-up`,
  the issuers in `before` and `after` (`first_record: true` instead of `before` on a database's
  first record) and `links_not_counted`; its start-up log names the people concerned. Run every
  server of one database with the same issuer: the last one started decides. A new link that
  replaces an old one records it in `PRINCIPAL_OIDC_LINKED`'s `detail.replaces`.
- `SIGN_IN_SETTINGS_CHANGED` events record `token_provider_window_days` in `before` and `after`
  from now on.
- The web interface offers the provider once `LAKANA_OIDC__ISSUER` is set: "Sign in with
  <provider>" first on the sign-in page, beside "Add a passkey" on an invite, and alone on a
  linked person's recovery link. The profile's Sign-in section links one's own account, Settings ›
  Sign-in shows the provider with its counts and the token window, and a person's page in Access
  shows the link with Unlink. A linked person confirms a guarded action at the provider and then
  presses it again. Without the setting the interface is unchanged.

### `lakana login` can sign in through the browser

- Migration `0090` adds the table `cli_sign_in_grants`, which holds the one-time grants of a
  command-line sign-in. Nothing has to be done: the upgrade runs with the others. Going back drops
  the table; a sign-in waiting in a browser has to start again, and the tokens it created stay.
- Against a server with OIDC sign-in on, `lakana login` run in a terminal now opens the browser,
  asks you to confirm, and saves a new personal API token named `lakana login on <computer>` that
  works for 90 days. `lakana login --paste` keeps the token prompt, `--token-stdin` is unchanged,
  and `--device` signs in a computer without a browser by a short code. Against a server without
  OIDC sign-in, when the server cannot say, and whenever stdin is not a terminal (a token piped
  in), `lakana login` asks for a token as before.
- The audit log has four new events, `SIGN_IN_CLI_APPROVED`, `SIGN_IN_CLI_DENIED`,
  `SIGN_IN_CLI_REFUSED` and `SIGN_IN_CLI_TOKEN_ISSUED`, beside the `PAT_ISSUED` of the token.

### A run records the connection it failed on

- Migration `0088` adds `failure_connection` and `error_type` to `task_runs` and
  `task_attempts`, and two indexes on `task_runs`. A Python task that fails with an error of a
  `lakana.ingest` helper stores the connection the helper was called with (only one the asset
  declares) and the exception's class name. Runs from before the upgrade keep both empty: nothing
  recorded what they concerned. Nothing has to be done: the upgrade runs with the others. Going
  back drops the columns and the indexes.
- `failure` on tasks, attempts and failed runs gains `connection` and `error_type`; a connection
  gains `last_run_failure`, the newest run that failed on it ([A run that failed on a
  connection](../reference/connections.md#a-run-that-failed-on-a-connection)). The Connections
  screen and `lakana connection show` show it, `lakana runs show` names the connection.
- The SDK: every error of `lakana.ingest` has `connection`, set by the helper (`None` for
  `ConnectionNotDeclared`, for a `UsageError` that is a mistake in the asset's code, and for an
  error your code raises). The connection's own configuration (another kind, a missing secret
  key, a token endpoint or CA certificate that does not work) raises the new
  `lakana.ingest.ConnectionSetupError`, a `UsageError`, which names it; code that catches
  `UsageError` catches it too. The task harness writes it into its
  result as `failure_connection`. A task image with an older `lakana` records no connection; a
  worker older than the server ignores the field.
- New values for a connection's secret now change its `updated_at` (`lakana connection update
  --password-stdin`, `--values-stdin`, and `lakana secret rotate` of the secret it uses), so its
  last test reads "tested before the last change" afterwards, as for any other change.

### Row filters and column masks are listed in pages (breaking)

- `GET /api/v1/row-filters` and `GET /api/v1/column-masks` take every filter as optional now, and
  the filters combine: `principal_name` or `group_name`, and `environment`, with `namespace` and
  then `table`. Without one they list every row filter or column mask, where they answered 422.
  `environment` alone lists that environment's.
- They come newest first, 100 per page by default (`limit`, at most 200). The next page's cursor
  is in the response header `X-Next-Cursor`, which is absent on the last page; the body stays a
  JSON array.
- A script that reads a table's policies in one request reads only its first 100 now: pass
  `limit` and follow `X-Next-Cursor`. The SDK's `row_filters.list` and `column_masks.list` still
  return every match, reading every page; `list_page` reads one page with its cursor, and `iter`
  yields them as the pages come. `lakana row-filter list` and `lakana column-mask list` list
  every match, and work without a flag now.
- Upgrade every `lakana` package (SDK and CLI) together with the server: an older client reads
  one request and so gets only the first 100 row filters or column masks of a list, without a
  sign that more exist.

### Queries run on DuckDB 2.0.1

The worker runs queries on DuckDB 2.0.1 instead of 2.0.0, a release of fixes, and
`lakana-worker` requires `duckdb>=2.0.1,<3` (was `>=2.0,<3`): a `pip install` of the worker
upgrades DuckDB with it.

- **One more download for a worker installed with `pip`.** Each DuckDB release has its own build
  of the `httpfs` extension, so such a worker downloads it once more on its first query (see
  [What leaves the machine](what-leaves-the-machine.md)). The container image already contains
  it. On a machine without internet access, put the extension for DuckDB 2.0.1 (the folder
  `v2.0.1/<platform>`) into the worker's extension directory before you upgrade, as
  [Install without internet access](../how-to/install-without-internet-access.md) describes; with
  `LAKANA_WORKER__EXTENSION_SOURCE=none` a worker without it refuses to start and names the path.
- **`x = ANY(ARRAY(SELECT ...))` and `ALL` compare `x` with the list's elements.** DuckDB 2.0.0
  refused them with "Cannot compare values of type ... in IN/ANY/ALL clause"; such a query now
  runs.
- **DuckDB 2.0.1's four new table functions are refused in queries**, like every table function
  but `range`, `generate_series` and `unnest`. The refusal of `parquet_page_index` says that it
  reads a file, and `duckdb_live_query_metrics` (the query process's own counters) is refused
  wherever a query calls it, like the other introspection functions. None existed in 2.0.0, so
  no query that ran before is affected.
- **A URL with a `..` segment is refused by DuckDB itself.** A query cannot name a file by URL
  (Lakana's checks refuse it first); behind those checks DuckDB 2.0.0 let `t1/../t2/` through
  to the object store, and 2.0.1 refuses it before any request.

### One density in the web interface

- The web interface has one density, compact: 32 px rows in lists and 24 px rows in data grids.
  The Density choice (Roomy or Compact) is gone from the menu under your name. A choice an
  earlier release stored in the browser is ignored, and nobody needs to do anything.
- Screens and their tables use the full width of the window; a long name in a list ends with
  an ellipsis and shows whole in a tooltip. A state in a list is a small pill.
- Alt+Left goes back from any page, as in the browser, unless the focus is in a text field or a
  dialog, a menu or a popover is open.
- Each list says how many rows it has above it, with its search on the left and its filters and
  a Refresh button on the right.

### Queries: New query, and Delete leaves an empty editor

- **New query** in the editor bar of **Queries**, or **Alt Shift N** (**⌥⇧N** on a Mac), clears
  the editor and the result and opens a new query. When the editor holds changes that are not
  saved, it asks first.
- Deleting a saved query now opens a new, empty query; before, its SQL stayed in the editor.
  To keep a copy, choose **Save…** and **Save as new** before you delete it.

## Notes for 0.22.0

### Say what a table is in its asset's header

An asset may declare `kind` (`fact`, `dimension`, `wide` or `staging`), `grain`, `key`,
`references` and `checks`, in its `/* lakana … */` block or as arguments of `@asset(...)`. A deploy
checks them against the rules of the kind and resolves each reference against the project and the
environment; a target you may not read gets the same message as one that does not exist. See
[Model fields](../reference/asset-front-matter.md#model-fields-kind-grain-key-and-references).

- `key:` is now allowed with every write mode: it says which columns identify a row. `write:
  merge` uses the same key.
- A key has at most 8 columns, a merge key's included; a deploy refuses a longer one. Shorten
  it to the columns that identify one row.
- When a run principal is bound to the repository, a deploy also checks that it may read every
  reference target outside the project, and names the run principal when it may not.
- A project that declares a model field deploys a version 9 manifest. `key:` alone counts, so
  every project with a `write: merge` asset deploys version 9 from this release on: upgrade every
  worker before you deploy it. A worker of an earlier release refuses the manifest.

### Generated key and reference checks (breaking)

A deploy turns `key:` into the checks `key_unique` and `key_not_null`, and each entry of
`references:` into a check `ref_<column>`. See
[Generated checks](../reference/checks.md#generated-checks).

- A hand-written check whose name the header now generates for its table (`key_unique`,
  `key_not_null` or `ref_<column>` on a table that declares `key:` or `references:`) is refused at
  the next deploy with ``A check named `key_unique` is generated for `TABLE`; rename `checks/…`.``
  Rename the file under `checks/`. So is a hand-written check whose name ends in ` (generated)`,
  which the commands use to mark a generated check.
- Generated checks count toward the 50 checks of a table, so a table close to the limit may be
  refused at deploy with ``more than 50 checks of table 'TABLE' (2 of them generated from the
  asset's header); …``. Remove or combine hand-written checks of that table.
- Every existing `write: merge` asset declares a key, so it gains `key_unique` and `key_not_null`
  at its next deploy. They take the project default: they block unless `checks.on_failure` in
  `lakana.yaml` says `warn`. A merge already keeps keys unique; if one fails, deduplicate the key
  columns, or set `checks: key: warn` in the asset's header.
- A merge keyed on a `float` or `double` column now fails its key checks at every run: they end
  `errored` with ``Key column `reading_id` is double, a floating-point type, so it cannot identify
  a row; …``, and a blocking one sets the table back. Cast the key column to a decimal, integer or
  text type in the asset, for example `CAST(reading_id AS BIGINT)`, and deploy again.
- A merge key of more than 8 columns is refused at deploy, as any key is. Shorten it to the
  columns that identify one row.
- A reference target that the project builds is now built before the table that references it.
  When it fails, or a blocking check sets it back, the tables that reference it are not built and
  end `upstream_failed`; `lakana run --select TABLE --upstream` builds the targets too.
- Migration `0052` marks each check result as generated or not; earlier results read as not
  generated. Projects with `write: merge` or any model field deploy manifest version 9, which only
  workers of this release run: upgrade the server and the workers together.
- Before it counts a generated check, the worker checks the columns and their types in the
  catalog: a key column may not be `float` or `double`, and a reference column must have its
  target column's type, where only `int` and `long` match each other. A mismatch makes the check
  `errored`, which blocks like a failure; the texts are in
  [Before a generated check counts](../reference/checks.md#before-a-generated-check-counts).
- `lakana check list`, `lakana table health`, REST and the SDK mark a generated check
  (`key_unique (generated)`, `"generated": true`).

### See a table's model in the catalog

`lakana table get` shows the model a table's header declares, `lakana table list NAMESPACE` and
`lakana search` take `--model-kind`, search finds a table by its grain, and
`lakana table references` shows the references in both directions. See
[Declare a table's model](../how-to/declare-a-tables-model.md).

- Migration `0054` stores, beside a task's message, what its check phase built it from, so that
  the message can be built again without a check its reader may not see. A message recorded
  before the upgrade is shown as it is, unless it names such a check.
- Migration `0053` adds the model to each table's row and a table `table_references`. Existing
  tables have no model until their project deploys again: until then `model` is `null`, a
  `--model-kind` filter leaves them out and search does not find them by their grain. Deploy each
  project once after the upgrade.
- A `lakana` CLI or Python SDK of an earlier release cannot read a search answer of this
  release: `lakana search` and `Client.search` fail with
  `TypeError: SearchHit.__init__() got an unexpected keyword argument 'model_kind'` as soon as a
  search has a hit, because those versions do not ignore a field they do not know. Upgrade the
  `lakana` package wherever it runs (laptops, CI, Python assets that search). From this release
  on, the SDK ignores fields it does not know in search hits and in an environment's usage.

### Declare a table's measures

A `fact` or `wide` asset may declare `measures:`: how each number is aggregated, whether it adds
up, and its unit or currency. A deploy turns them into the generated check `measures`, which makes
sure at every run that each measure's type suits its aggregation. See
[Measures](../reference/asset-front-matter.md#measures).

- Migration `0057` adds the table `table_measures`, which holds each table's declared measures.
  It is empty until the next deploy of a project that declares them: deploy such a project once
  after the upgrade.
- A project that declares `measures:` deploys a version 10 manifest: upgrade the server and every
  worker before you deploy it. A worker of an earlier release refuses the manifest. The message
  `checks: takes only key and references` now reads
  `checks: takes only key, references and measures`.

### Translated labels and descriptions (breaking)

An asset header may give a table and its columns a `label:`, and a project may translate its
labels and descriptions into more languages in `translations/<language>.yaml`
([Translations](../reference/translations.md)).

- A project that declares `main_language`, a label or a translation deploys manifest version 11:
  upgrade the server and every worker before you deploy it. A worker of an earlier release
  refuses the manifest. Every other project keeps its manifest version.
- A project with translation files must declare `main_language:` in `lakana.yaml`; nothing
  changes for a project without them.
- **Breaking:** every deploy now reads the path `translations` at the root of the repository. A
  repository that already has a `translations` folder or file there for something else is refused
  (for example ``translations/ holds only one <language>.yaml file per language, …``): rename it,
  or move it out of the root, before you deploy.
- During a rolling upgrade, a worker of an earlier release that claims the deploy refuses
  `main_language:` and `label:` with `Extra inputs are not permitted`, not with "update the
  worker". Upgrade every worker before you deploy such a project.
- A section of `lakana.yaml` or an asset header that is not a mapping is now refused with
  ``must be a mapping of keys to values (`key: value`), not a list or a single value``, instead
  of pydantic's `Input should be a valid dictionary or instance of …`.
- Migration `0058` adds the table `text_translations` and the label and language columns. They
  are empty until the next deploy of a project that declares labels or translations: deploy such
  a project once after the upgrade. Existing descriptions show unchanged.
- Set `LAKANA_MAIN_LANGUAGE` before upgrading if your existing descriptions are not in English:
  they are shown as texts in that language.
- `PATCH …/tables/{name}` and `PUT …/tables/{name}/columns/{column}/description` take `label`
  beside `description`, and `?lang=` for the language edited. `description` is no longer
  required: send one of the two or both. A body with neither is still `422`, and a body that sends
  only `description` works as before. Both routes now answer with the texts in the reader's
  language, as `GET` does.
- `lakana table describe` takes `--label` and `--lang`; `--reset` removes the label's edit too. Its
  usage error is now `Give --text TEXT and/or --label LABEL to set, or --reset to go back to the
  project's texts.` `lakana me set --language` sets your own language
  ([Descriptions](../reference/descriptions.md#your-own-language)).
- An edit of a description or a label through the API now follows the rules a deploy applies to
  header and translation texts: it is stored without surrounding spaces, and a line or paragraph
  separator, a bidirectional control or another control character than a newline or tab is
  refused (`… must not contain a surrogate, a control character other than a newline or tab, a
  bidirectional control or a line separator. Remove those characters …`). A description's
  Windows line endings become newlines; a label with a line break is refused. An existing edit
  is shown as it is; only a new edit is checked. An edit cannot add a language once a table has
  texts in 50 languages besides its main one; a deploy still brings at most 50 translation
  files and does not count the languages of edits.
- `TABLE_DESCRIBED` and `COLUMN_DESCRIBED` audit events gain `language`, and `label_old_length`
  and `label_new_length` when the label was sent; `old_length` and `new_length` are present only
  when the description was sent.

### A run that removes or retypes a column says so

Migration `0056` adds what a task's writes did to its table's columns. A run whose write removes a
column, or changes its type in a way that does not widen, now says so on its task in
`lakana runs show`; an administrator also sees there which row filters and column masks to create
again ([The run that changes a column says so](when-columns-change.md#the-run-that-changes-a-column-says-so)).

- **Webhooks:** a job with `notify:` sends the new event `columns_changed` for such a run when it
  succeeds, and adds a line to a `failed` or `recovered` message. A receiver that branches on
  `event` and expects only `failed` and `recovered` must handle or ignore `columns_changed`
  ([When a message is sent](../how-to/get-told-when-a-job-fails.md#when-a-message-is-sent)).
- **Audit log:** a commit through the Iceberg REST catalog that removes or replaces a column
  records the new event `TABLE_SCHEMA_CHANGED`, with the row filters and column masks it affects.

### What a change breaks in other repositories

A deploy that stops building a table, or removes a column, now also names the assets of other
repositories that read it, besides their references, measures, checks and glossary terms. A run
that changes a column's type in a way that does not widen names, under the task's note, what other
repositories use the column for, in `lakana runs show` and in `impact_warnings` on each task of the
REST API and the SDK
([Find what a change breaks](../how-to/find-what-a-change-breaks.md#what-a-run-that-changes-a-column-type-tells-you)).
No migration: the run stores it with the task's column change. The text of the deploy warning
changed from ``which other repositories' declarations use; … — the declarations:`` to
``which other repositories' declarations or assets use; … — what uses it:``; a script that
matches the old text needs the new one.

### Checks that never finish end the run

Migration `0059` counts the tries of a task's checks after its write. A task whose checks never
give a verdict (its worker is lost in every try, or the checks cannot start) used to be tried
again until somebody ran `lakana runs cancel`. After 5 more tries the table is now set back and
the task fails with the new code `checks_unfinished`, so the run ends `failed` and a job with
`notify:` sends its `failed` message ([A run that does not end](../how-to/check-your-data.md#a-run-that-does-not-end)).
A task that waits for its checks when you upgrade starts counting from zero. A worker that is
stopped on purpose (a drain, a restart for a deploy) does not use up a try.

- **Upgrade the workers together with the server.** A worker of the previous release does not
  know the new code and cannot finish such a set-back: when workers of the previous release take
  both set-back claims, the table is still set back, but the task may end `worker_lost` instead of
  `checks_unfinished`. The same happens, with any workers, when both set-back claims are lost: the
  run still fails and sends its `failed` message, without the "Checks never finished" line.
- **More than 5 retries:** if you raised `LAKANA_RUN__MAX_RETRIES` above 5 and a project asks for
  `retries` of 6 or more, a check whose count keeps failing for a temporary reason used to end
  `errored` on the last attempt (a `warn` check kept the data). It now reaches the 5 tries first:
  the table is set back and the task fails with `checks_unfinished`, whose message names that
  cause.

- **Programs:** a client that branches on failure codes treats a code it does not know like
  `internal`, so nothing breaks; to show it, add `checks_unfinished`
  ([Why did it fail?](../reference/why-did-it-fail.md)).
- **Webhooks:** the `failed` message gains the field `checks_unfinished` (json) or a line
  (slack, teams) when such a task is in the run; the payload version stays 1.
- **Alerts:** the worker with the scheduler role logs the new code `checks_unfinished`
  ([Log events](../reference/log-events.md)).

### Layer rules

`lakana.yaml` may declare `layers:`: which layers bronze, silver and gold may read, how their
assets are written and which kinds they declare. Every deploy and dry run checks every asset
against them and refuses one that breaks a rule, naming the rule and the fix. A project without
`layers:` deploys exactly as before. See [Keep layers apart](../how-to/keep-layers-apart.md).

- **Upgrade the workers first.** A worker of an earlier release refuses `layers:` as an unknown
  key, so a deploy it takes fails instead of skipping the rules. Declare `layers:` only once the
  server and every worker run this release.
- No migration and no manifest version: the rules are recorded in the manifest only when
  declared.

### Keep the history of a dimension

A SQL asset can keep every version of a dimension's rows with `write: history`, and a fact can
point at the version valid at its own time with `references: {customer_id: {to:
gold.dim_customer, at: ordered_at}}`. See [Keeping the history of a dimension](../reference/history.md).

- **Upgrade the workers first.** A project that uses `write: history` or `at:` deploys manifest
  version 12 (13 when it also has a `glossary/` folder), which a worker of an earlier release
  refuses with a message naming the upgrade.
- Migrations `0060` and `0061` add two empty columns; nothing is migrated.
- The medallion default of `layers:` in `lakana.yaml` now allows `history` in gold. A project
  that copied the earlier default keeps its own rules.
- **A SQL write run marks its snapshot.** Every table write a SQL asset makes (`replace`,
  `append`, `merge` or `history`) now carries the snapshot property `lakana.task-run-id`, the
  run's task. A history write uses it to refuse a second write of one run. Nothing you set or
  read is affected.
- `lakana table references` shows an `at` column when a reference has a time.
- A Python asset keeps history with `@asset(write="history", ...)`: its project's lock needs
  `lakana` of this release, since an earlier `lakana` in the task refuses the task's description.

### A business glossary (breaking)

A repository can keep business terms under `glossary/`: names, definitions, synonyms, owners and
links to the tables and columns they are about, checked and deployed with the project. See
[Glossary](../reference/glossary.md).

- **Upgrade the workers first.** A project with a `glossary/` folder deploys manifest version 13,
  which a worker of an earlier release refuses. Every other project keeps its manifest version.
- Migration `0062` adds the glossary's tables, empty until a project with `glossary/` deploys.
- **Breaking:** every deploy reads the root path `glossary`. A repository whose root has a file
  named `glossary`, a folder named `glossary` in another case (such as `Glossary`), or a
  `glossary` folder for something else (with `.yml` files, subfolders, symlinks, or YAML files
  that are not glossary terms) is refused at deploy. Rename or remove that content, or move it
  out of the root, before you upgrade.

### Choose what a table health signal does

A table's header, an `@asset(health=...)` argument or `lakana.yaml` can set each health signal to
`warn`, `block` or `off`. See [Table health](../reference/table-health.md#effects-warn-block-off).

- **Upgrade the workers before deploying a project that declares `health:`.** Such a project deploys
  manifest version 14, which a worker of an earlier release refuses. Every other project keeps its
  manifest version.
- A deploy refuses an unknown signal, a column the table does not have, `block` on `freshness` and
  `health:` on a view, with the file and the next step.
- **Existing `notify:` targets now also get `health` messages** for the tables their job builds,
  because every signal warns by default. Such a message has `"event": "health"`, an empty `run_id`
  and a `table` and an `alert` key ([Get told when a job fails](../how-to/get-told-when-a-job-fails.md)).
  A receiver that reads `event` or needs a `run_id` must handle it. To stop them, set
  `health: {SIGNAL: off}` for the signals you do not want, or `health: off` for all of them, in the
  asset header or in `lakana.yaml`.
- A deploy refuses a hand-written check named like the `health_<signal>` check that a `block` entry
  of its table generates, such as `checks/silver/orders/health_volume.sql` with
  `health: {volume: block}`: ``A check named `health_volume` is generated for `silver.orders`; rename
  `checks/silver/orders/health_volume.sql`.`` Rename the file.
- A `block` signal that a commit could not judge (unreadable files, a computing error, nothing
  recorded) makes its check `warned`, with the reason, instead of passing; the run goes on. A deploy
  refuses `block` on a column past the 200th of the `SELECT`, and `lakana table get` marks a
  `block` entry that can never be judged (`health_never_judged` in REST and the SDK). See
  [When a signal could not be judged](../reference/table-health.md#effects-warn-block-off).

### Late files are read once

`files.read(since=...)` now also reads a file whose time is up to 24 hours before `since`, once,
if the asset's table has not recorded it as read: a file moved in with `mv`, a large S3 upload
dated by its start, or one that shares the watermark's time. Pass `lookback=` to change the
window, up to 30 days. See [Reading only new files](../reference/ingest.md#reading-only-new-files).

- Migration `0065` adds the record of the files each run read, empty until the next run.
- **Upgrade the server and every worker before the projects' `lakana`.** An older worker sends
  no record, and `files.read` then reads strictly after `since`, as before.
- The first run after the upgrade takes every file at or before the table's watermark as read,
  so nothing is read twice, and records those inside its own window (24 hours by default) for
  the runs after it. Raising `lookback=` later reads the never-recorded files of the extra
  window once.
- A task image with an older `lakana` records nothing; the next run with the current one seeds
  the record again the same way.
- A run that writes no rows records nothing.
- With `since=`, `max_files=` counts only the new and late files a call reads. The files inside
  the window, read or not, may number ten times `max_files` (at least 100,000). An asset over a
  busy folder whose lookback window holds more files than that, such as one with more than
  100,000 files in its last 24 hours at the default `max_files`, fails with a message naming the
  window: pass a shorter `lookback=` or raise `max_files=`. An hourly asset that reads 500 new
  files a run is not refused for the 12,000 it already read in the last day.
- A table that records 100,000 files or more within 30 days keeps running: the worker hands
  over the newest 100,000 and takes older files as read, so a late file older than those is not
  caught. A run that reads more than the record takes (100,000 files, or about 60 MiB of their
  names) records the newest that fit instead of failing.
- Only a set-back or a replace of the table makes recorded files count as unread again.
- An incremental asset (`files.read` with `since=`, also `since=None`) now refuses a file whose
  name is not valid UTF-8 (such as a Latin-1 name from an SMB share) or is longer than 1,024
  characters, since Lakana cannot record it; nothing is read. Rename the file, or narrow the
  pattern so that it does not match. Without `since=` such a file is still read.
- With `modified_from=`, a dated file rewritten with a new size during its day is read again
  whole. Write each dated file once, or use `write="merge"` with a key.

### Memory, processor time and bytes read of each attempt

Every query run and every task attempt now records its peak memory, its processor time and the
bytes it read. `lakana task history JOB TASK` lists them for one task across runs
([Which task needs the most memory](../how-to/instance-health.md#which-task-needs-the-most-memory)). Migration `0068` adds the columns; they
are nullable and need no action, and attempts from before the upgrade show `—`.

Three things must be in place before the figures appear:

- **A Compose bundle needs two lines on the launcher.** An existing `compose.yaml` does not have
  them: under the `launcher` service add the environment variable
  `LAKANA_LAUNCHER__CGROUP_ROOT: /host/cgroup` and the read-only volume
  `/sys/fs/cgroup:/host/cgroup:ro`, or copy them from a fresh bundle
  ([Upgrading](../how-to/deploy-with-compose.md#upgrading) shows how to compare). Without them a
  task in a container shows `—` for memory and processor time. The mount exposes the host's whole
  cgroup tree read-only; the launcher's code reads only the files of the containers it started
  ([Peak memory and processor time of a task](../how-to/run-python-tasks-in-containers.md#the-launcher)).
- **Upgrade the launcher together with the workers.** A worker that is newer than its launcher
  shows `—` for the container figures.
- **Lock Python projects again.** A Python task reports its peak memory and the bytes it read
  through the `lakana` package locked in the project, so a project locked to an earlier release
  shows neither. Run `uv lock --upgrade-package lakana` and deploy.

### Row filters and column masks follow renamed columns

A row filter or column mask now follows its column when the column is renamed. Reads that were
refused after a rename are allowed again; a column that was dropped, dropped and added again, or
replaced by a type change still refuses reads, with a message that names the column the policy
was created for.

Policies created by earlier releases are bound to their columns by the worker in the background
after the upgrade, from the version of the table they were created against. A policy made before
0.13.0, whose table has had a column it uses renamed since, cannot be bound exactly and keeps
the old rule: reads are refused after a rename until the policy is created again for the column
it is meant for and the old one is revoked. Find them with `lakana row-filter list` and
`lakana column-mask list`: the `bound` column says `no` for such a policy (`"bound": false` in
`--output json`, `bound` in the SDK and REST API), `yes` for every other. While the backfill has not
reached a policy yet it also says `no`. The worker that holds the scheduler role binds them once
when it starts and then every `LAKANA_RUN__SWEEP_INTERVAL` seconds (3,600 by default), 50 row
filters and 50 column masks per pass. With `LAKANA_RUN__SWEEP_INTERVAL=0` it never does. A policy
that still says `no` after its pass stays so for good. The usual causes: the expression writes a
qualified column (`t.col`) or does not parse; the schema it was created against is no longer in the
table's metadata; a column name is missing from that schema or matches two columns that differ
only in case; or a column was renamed and the policy recorded no schema. Have an administrator
create the policy again for the column it is meant for, then revoke the old one.

## Notes for 0.21.0

### Python tasks: builds that cannot succeed fail at once, and a task proves its write

An environment build fails for good, without retries, when a package's own build from its source
fails or a package has no file for the worker's platform: every attempt would build it the same
way. Depend on a version with a wheel for the platform, run `uv lock` and deploy again. A build that
failed on the network is still retried. An asset that reads its own table, which does not exist
yet, now fails before its environment is built.

A Python task now counts as succeeded only when the table holds its own write: each snapshot a task
writes carries `lakana.task-run-id` and `lakana.task-claim` in its snapshot summary, and a change
somebody else made fails the attempt with `… holds no write of this attempt: another writer changed
it. …` (cause `conflict`). An append or merge that found nothing new still succeeds. A snapshot
summary that a client sends through the Iceberg REST catalog or the API loses both properties: only
the platform sets them.
The server sets both properties; a worker of this release next to an older server fails every
Python task that way, so upgrade the server and the workers together, as always. In the Compose
bundle a new worker can start a few seconds before the new server answers; a Python task that ends
in that window fails this way, and running it again is enough. See
[Python assets](../reference/python-assets.md#failure-retry-and-cancel).

### Python assets can change their table's columns

A Python asset that replaces its table may say `@asset(evolve_schema=True)`: each run then gives
the table the columns the function returns, with the rules of a SQL asset's `evolve_schema`, and a
column it no longer returns is removed from the table. Without it nothing changes: a changed
output schema fails the run as before, and the message now names `evolve_schema=True` as the
next step. It needs this release's `lakana` in the project's lock. A column whose type changes
without widening is a new column, so a row filter or column mask that uses it refuses its reads
until an administrator creates it again. Before you remove a column others
read, see [When a table's columns change](when-columns-change.md).

### Connections: name each source once per environment

`lakana connection create NAME --env ENV --kind KIND ...` stores a source system's address,
settings and secret once per environment; `list`, `show`, `update`, `delete` and `test` manage it
([Connections](../reference/connections.md)). Migration `0049` adds the connections, their tests
and the secret use `connection`; `0050` records the key a merge run matches rows on. Managing
connections needs `MANAGE_CONNECTION` on the environment, which `ADMIN` and `DATA_ENGINEER` carry:
existing grants need no change. An asset names the connections it reads
(`@asset(connections=["crm-db"])`), a deploy refuses a name its environment does not have, and a
running task fetches the credential with its own token, never from a variable or a file; every
fetch is audited (`lakana audit list --kind connection`). A project whose asset declares a connection
gets manifest version 7, which a worker of an earlier release refuses: upgrade the workers before
you deploy one. [Load data from a source](../how-to/load-data-from-a-source.md) walks through a
first one.

### Python assets may return an Arrow table

A Python asset may return a `pyarrow.Table` as well as a `polars.DataFrame`; the `lakana.ingest`
helpers return Arrow, so an asset can return what they read. The harness that accepts it is the
`lakana` package in the project's own environment: lock the project with this release's `lakana`
before an asset returns Arrow; an earlier one fails the run with
`the asset must return a polars DataFrame, got pyarrow.lib.Table`. See
[Python assets](../reference/python-assets.md).

### `lakana[assets]` is larger

`lakana[assets]` gains six packages for the ingest helpers: `fastexcel`, `obstore`,
`adbc-driver-manager`, `adbc-driver-postgresql`, `adbc-driver-sqlite` and `PyMySQL`. Its wheels
for CPython 3.14 on Linux x86-64 grow from 112.5 MB to 131.2 MB (download size, measured from
`uv.lock`), so each environment build downloads about 19 MB more. A project locked earlier keeps
its old lock until you run `uv lock --upgrade-package lakana`; it needs the new packages only for
the helpers. The extras themselves are unchanged (`server`, `assets`); the repository's `uv.lock`
gains a dependency group `check`, the packages of the connection check that `Dockerfile.task`
installs (see "Connection tests check database and GCS credentials" below).

### Load a local file into bronze with `lakana load`

`lakana load FILE TABLE` loads a CSV, Parquet, Arrow, JSON, NDJSON or spreadsheet file into a
table of the bronze layer once, after showing its schema and row count; a bare name means
`bronze.<name>` ([`lakana load`](../reference/load.md)). The server refuses any other layer, for
the CLI, the SDK and a raw request alike: transform bronze into silver with an asset. Nothing is
to change for an upgrade; the route needs the server and the CLI of this release.

### Start an ingestion project with `lakana init --template`

`lakana init DIRECTORY --template ingest-files`, `ingest-sql` or `ingest-rest` writes a project
with one asset that reads a source incrementally, and a README with the connection to create.
Existing projects are not changed. See
[Load data from a source](../how-to/load-data-from-a-source.md).

### Start a project with a Python asset with `lakana init --template python`

`lakana init DIRECTORY --template python` writes the sample project, one Python asset built from
two of its tables, a `pyproject.toml` that depends on `lakana[assets]`, and runs `uv lock`, so the
project deploys as written. It needs `uv` on your `PATH` and network access to the public package
index. Existing projects are not changed. See
[Build a table with Python](../tutorials/python-sample.md).

### The Compose bundle mounts ingestion roots

A bundle's `.env` gains `LAKANA_INGESTION_ROOTS`, a JSON object of root name to absolute host
directory (`{}` by default), which `compose.yaml` passes to the launcher as
`LAKANA_LAUNCHER__INGESTION_ROOTS`: each root is mounted read-only into a task whose `directory`
or `sqlite-file` connection names it. To use it, add the line to an older `.env`
(`LAKANA_INGESTION_ROOTS='{"exports": "/srv/exports"}'`), replace `compose.yaml` with this
release's, and run `docker compose up -d --wait`. A bundle whose `.env` lacks the key, or whose
`compose.yaml` is older, has no roots, as before. See
[Files on this host](../how-to/deploy-with-compose.md#files-on-this-host).

### Read files with `lakana.ingest.files`

`lakana[assets]` gains `fastexcel` (for spreadsheets) and `obstore` (for S3, GCS and Azure Blob
Storage), so a project locked earlier runs `uv lock --upgrade-package lakana` to pick them up.
`lakana.ingest.files.read` and `files.list` read CSV, Parquet, JSON and spreadsheet files from
`s3`, `gcs`, `azure`, `http` and `directory` connections, through the task's egress proxy under
the Docker runner; see [the ingest helpers](../reference/ingest.md). CSV, JSON and NDJSON files
must be uncompressed UTF-8: a compressed one is refused before it is parsed.

### Read databases with `lakana.ingest.sql`

`lakana[assets]` gains the ADBC drivers of PostgreSQL and SQLite (`adbc-driver-manager`,
`adbc-driver-postgresql`, `adbc-driver-sqlite`) and `PyMySQL`, so a project locked earlier runs
`uv lock --upgrade-package lakana` to pick them up. `lakana.ingest.sql.read` runs one read-only
query on a `postgresql`, `mariadb` or `sqlite-file` connection, with values bound to `:name` placeholders;
see [the ingest helpers](../reference/ingest.md#sql).

### Connection tests check database and GCS credentials

`lakana connection test` now logs in to a `postgresql` or `mariadb` connection with its secret
(`SELECT 1` in a read-only transaction; MariaDB over TLS as its `tls` says), opens a `sqlite-file`
connection's file read-only as a SQLite database, and checks a `gcs` key by signing a token request
to Google's token endpoint and listing at most one object. A refused login or key is
`credentials`. A `gcs` key whose `token_uri` names another host than `oauth2.googleapis.com` is
`credentials` too, and nothing is sent; store the key file Google gave you. See
[Test a connection](../reference/connections.md#test-a-connection).

**Breaking, for the local runner only.** The check runs on the worker's own Python there, and it
needs the database drivers: a test of a `postgresql`, `mariadb` or `sqlite-file` connection now
fails unless `lakana[assets]` is installed next to the worker. The message names the module and
what to install. Install `lakana[assets]` in the worker's environment, or use the Docker runner.
A `gcs` key needs nothing more: the worker already has what signs it.

Under the Docker runner nothing is to install: each task image now holds a check environment,
`/opt/lakana-check-env`, with exactly the check's drivers (installed by hash from the release's
lock, owned by root and read-only), so **each task image grows by 46.7 MB**. Pull the task
images of this release together with the launcher and the workers, as every release asks; a test
on a task image of an earlier release ends `failed` with ``the task image has no connection check
(/opt/lakana-check/check.py and its environment /opt/lakana-check-env) ...``. A task image you
build yourself needs `dist/check-requirements.txt`, the check environment's packages exported from
`uv.lock`, in its build context first; the header of `Dockerfile.task` shows both commands.

### Read REST APIs with `lakana.ingest.rest`

`lakana.ingest.rest.read` reads a JSON REST API through an `http` connection, by page number,
cursor or next link (OData's `@odata.nextLink` included), with the connection's auth and retries
within a time budget; see [the ingest helpers](../reference/ingest.md#rest). It needs no new
package.

`files.read` now refuses a JSON or NDJSON file that nests arrays and objects more than 100 levels
deep, with a `FileShapeError` naming the file: such a file could crash the task at about 10,000
levels, and no table needs more than 100.

### Connection tests check http credentials; `files.read` reads `oauth2` connections

`lakana connection test` now sends one `GET` of an `http` connection's base URL with its auth;
an `oauth2` connection first gets a token from its `token_url`. A refused credential (401 or 403,
or a token endpoint that refuses the client) is `credentials`, where the test said "credentials
not checked yet" before; a base URL that answers neither 2xx nor a refusal (a 404, say) stays
`ok`, with "credentials not refused". A base URL that answers 5xx (or 429) is now `failed`
("test again later"), where it was `ok` before. Nothing is to install, under either runner, and the task
image does not grow. `files.read` now reads an `http` connection with `auth: oauth2`, and sends a
connection's credential only to the scheme, host and port of its `base_url`. See
[Test a connection](../reference/connections.md#test-a-connection).

### Builds and tasks never reach the Docker host's gateways or names; list its other addresses

**Breaking.** Under the docker runner, builds, tasks and connection tests no longer reach the
gateway address of any Docker network (such as `172.17.0.1`, where the Docker host itself
answers) or the Docker host's well-known names (`host.docker.internal`,
`gateway.docker.internal`, `docker.for.mac.host.internal`, `docker.for.mac.localhost`,
`docker.for.win.localhost`). A package index or a source on the Docker host that a build or a
task reached that way is now refused (`... is not reachable through this proxy`): reach it by
another address of the host, one you do not list in `LAKANA_EGRESS_REFUSED`, or move it off the
host.

The host's other addresses are refused only when you list them: add every address of the Docker
host (`ip -br addr`: LAN address or subnet, VPN or Tailscale `100.64.0.0/10`, `virbr0`, and on
Docker Desktop `192.168.65.0/24`) to the Compose `.env` variable `LAKANA_EGRESS_REFUSED`
(`LAKANA_EGRESS_REFUSED=192.168.1.0/24,100.64.0.0/10`), replace `compose.yaml` with this
release's, which passes it to the launcher as `LAKANA_LAUNCHER__EGRESS_REFUSED`, and run
`docker compose up -d`. Without Compose, set `LAKANA_LAUNCHER__EGRESS_REFUSED` on the launcher
itself.

Upgrade the launcher and the workers together, as the bundle does: a task request now always
carries its `egress` and `relay` fields, so a worker and a launcher of different releases refuse
each other's requests (`the launcher refused the task: run takes exactly the fields ...`) and
every Python task fails until both run this release. Services on the
Docker host that Lakana's containers should not reach are safest bound to `127.0.0.1`. See
[Addresses builds and tasks never reach](../reference/network-settings.md#addresses-builds-and-tasks-never-reach).

### Tasks in containers reach the connections their asset declares

Under the docker runner a Python task whose asset declares connections now reaches exactly their
endpoints: HTTPS through the `egress` service, databases and `tcp` through a relay the launcher
starts for the task, directories as read-only mounts of `LAKANA_LAUNCHER__INGESTION_ROOTS`
(`LAKANA_INGESTION_ROOTS` in the bundle's `.env`, see "The Compose bundle mounts ingestion roots"
above). Before,
such a task reached the server only. A task without connections is unchanged. The `egress` service
is now needed for tasks with HTTPS or database connections, not only for builds: the bundle's
`compose.yaml` has it; without it running, those tasks fail with ``tasks with connections need
the `egress` service ...``. Upgrade the launcher, `egress` and the workers together, as with every
release (the relay runs in the `egress` service's image). See
[Connections: what a task reaches](../how-to/run-python-tasks-in-containers.md#connections-what-a-task-reaches).

### Connection tests run under the docker runner

`lakana connection test` now runs on workers with the docker runner too, the Compose bundle's
default: the launcher runs Lakana's own check in a container of the task image, with the network
rules a task with that connection gets. Before, a test waited for a worker with the local runner.
Upgrade the launcher, the task images and the workers together, as the bundle does: a launcher of
an earlier release refuses the check (`the launcher refused the check: op must be one of ...`),
and the test ends `failed` naming the upgrade. Each task image now holds the check, one file at
`/opt/lakana-check/check.py`, which the image runs on its check environment
(`/opt/lakana-check-env`); a task image you build yourself from this release's `Dockerfile.task`
has both too (see "Connection tests check database and GCS credentials" above). See [Test a connection](../reference/connections.md#test-a-connection).

### A Python asset's parameter `ctx` is not an input

A parameter named `ctx` now receives the asset's context and is never an input. A project whose
asset reads a table into a parameter `ctx` (`inputs={"ctx": "silver.orders"}`) fails its deploy
with ``` `ctx` is the asset's context; give the input another parameter name ```: rename the
parameter and its entry in `inputs`, then deploy again. A project version deployed before the
upgrade keeps reading that input into `ctx` until you deploy a new one. An asset whose function
has a parameter `ctx` but whose project is still locked to an earlier `lakana` fails with a
`TypeError` (the missing argument `ctx`), because that release's harness never passes it: lock
the project again with this release's `lakana` and deploy.

### Assets append and merge with `write:`

An asset says how a run writes its table with `write: replace` (the default), `append` (with
`watermark:`) or `merge` (with `key:`); see [Write modes](../reference/asset-front-matter.md#write-modes).
`materialize: incremental` with `incremental_key:` keeps working as the older spelling of
`write: append`, and a deploy prints a hint. A project version that spells `write: append` or
`merge` has manifest version 8, which a worker of an earlier release refuses: upgrade the workers
before you deploy such a project. A Python asset's `materialize="incremental"` is now refused
with a message that points at `write="append"`.

A Python asset that appends, merges or declares a connection receives a newer task description,
which only the `lakana` package of this release reads: its project must be locked with this
release's `lakana`, as after every upgrade (see the lock row of
[Failure, retry and cancel](../reference/python-assets.md#failure-retry-and-cancel)). Until then
such an asset fails with `the task process exited with status 2 without a result: the harness
refuses a task description it does not understand …`; an asset that replaces and declares no
connection runs as before. A Python asset that appends must
return only the rows past `ctx.watermark()`: see [The asset's context](../reference/python-assets.md#the-assets-context).

### Builds reach a package index on any port

Under the docker runner a build now reaches each package index on the port of its URL, with a
credential or without: a registered index on another port than 443 no longer needs a credential
(the limit of 0.20.0). Upgrade the launcher and the workers together, as the bundle does: a
worker of 0.20.0 and a launcher of this release (or the other way round) refuse each other's
build requests (`build takes exactly the fields ...`), and the task fails until both are
upgraded. The shared build caches get new names, so the first build of each environment after
the upgrade downloads its packages again.

### The docker runner trusts a private certificate authority

`LAKANA_RUN__CA_BUNDLE` now works with the docker runner too: builds and tasks of both runners
trust Mozilla's roots plus the certificates of that file, which the worker mounts read-only at
`/trust/trust.pem` in each build and task container and names in `SSL_CERT_FILE` and
`LAKANA_CA_BUNDLE`. In a Compose bundle, mount the file into the `worker` service read-only and
set the variable there; see
[The trust bundle of builds and tasks](../reference/network-settings.md#the-trust-bundle-of-builds-and-tasks).

**Breaking** for a worker that already sets it with the local runner:

- The worker checks the file at start. A file over 1 MiB, without a certificate, with a private
  key, with a damaged or cut-off certificate block or in OpenSSL's `TRUSTED CERTIFICATE` form
  now **stops the worker**, with a message that names the setting, the file and the cause;
  before, the local runner passed any file on. Give a PEM file of certificates only. The local
  runner also refuses to write its copy of the bundle into a cache directory other users can
  write to.
- Only the file's certificate blocks are used. Local builds trust **Mozilla's roots plus the
  file**, where before they trusted the file alone: public indexes such as PyPI are now trusted
  next to it.
- Local **tasks** used to get no `SSL_CERT_FILE`, so Python's `ssl` (and `urllib`) trusted the
  host's system store. Now `SSL_CERT_FILE` names Mozilla's roots plus the file, and that
  **replaces the host's system store** for them. A corporate authority installed only in the
  system store (`update-ca-certificates`, `update-ca-trust`) is no longer trusted by a local task:
  put every private authority your tasks need into the `LAKANA_RUN__CA_BUNDLE` file.

Upgrade the launcher and the workers together, as the bundle does: a worker of 0.20.0 and a
launcher of this release (or the other way round) refuse each other's requests
(`run takes exactly the fields ...`), and tasks fail until both are upgraded.

### A cancel stops an environment build

A cancel, a drain past its grace or a lost lease now stops a task's environment build at once,
with either runner, instead of waiting for it to end (up to `LAKANA_RUN__VENV_BUILD_TIMEOUT`,
600 s). Nothing of the stopped build is kept: the next run of the project builds its environment
again.

### Only the worker that started a task can stop it

The launcher stops a task or a build only for the worker that started it, also when a worker's
connection closes. Nothing changes for a bundle whose workers and launcher run the same release.
A worker of 0.20.0 next to a launcher of this release cannot stop its tasks (the launcher
refuses its stop request), so its cancelled tasks run until their timeout: upgrade the workers
and the launcher together.

### One build holds at most 32 connections of the egress proxy

`egress` lets one build hold at most 32 connections at once
(`LAKANA_EGRESS__MAX_CONNECTIONS_PER_NETWORK`), so a build cannot take the connections other
builds need; a build past it gets a `503` that names the setting. Builds now download at most
16 packages at once (uv's own default is 50), which stays within it. A build whose own code opens
many connections may need the setting raised under `egress` in `compose.yaml`; see
[The egress proxy](../how-to/run-python-tasks-in-containers.md#the-egress-proxy).

### A standard PIVOT pivots

`SELECT * FROM gold.sales PIVOT (sum(amount) FOR region IN ('eu', 'us'))` and the standard
`UNPIVOT (...)` now return pivoted rows; before, Lakana dropped the clause and returned the
table's rows unchanged, with no error. The same held for a `TABLESAMPLE` after a table name and
for the second table of a join written in parentheses (`FROM (gold.a JOIN gold.b ON ...)`). A
query, view or asset that used one of these returns different rows after the upgrade. A clause
Lakana cannot apply to a table (`AT (...)`, `ONLY`, `WITH ORDINALITY`, a table hint) is now
refused instead of dropped; see
[Clauses after a table name](../reference/sql-in-queries.md#clauses-after-a-table-name).

### An operator called by name is refused

A query that calls an operator as a function, such as `"<"(id, 'a')`, `main."="(a, b)` or
`"IS DISTINCT FROM"(a, b)`, is now refused with a message that says to write the operator
itself (`id < 'a'`). On DuckDB 2.0 such a call could fail with an internal error. A view or an
asset written this way needs the operator written as an operator.

### A date outside the timestamp range no longer fails a filtered read

A row filter that compares a date with a timestamp (`born < seen`) used to fail every read it
covered when a row held a date outside the timestamp range (a year such as 300000). Such a row is
now hidden by the filter instead, and the read succeeds. See
[Filter rows](../how-to/filter-rows.md).

### Lineage shows a moved and dropped table the same way from every table

A dropped table that had been renamed into another namespace used to be shown or hidden in
`table lineage` depending on which table you started from. It is now judged by the last name
Lakana recorded for it: it is shown, under that name, to a reader of that name's namespace, and
hidden from a reader of only its earlier namespace.

### A job can start after each deploy

A job with `on_deploy: true` in `lakana.yaml` starts after each deploy that makes another
project version current, as whoever deployed; runs started this way have the trigger `deploy`
(`lakana runs list --trigger deploy`). A deploy through a CI token starts them only when its CI
trust rule opts in: the new rule setting `start_on_deploy_jobs` (`lakana ci-trust update RULE_ID
--start-on-deploy-jobs`) is false on every existing rule. The key is off by default, so existing
jobs do not change, and a project that does not use it keeps its manifest. Migration `0051` adds
the record of these starts to each deploy (`job_starts` in `GET .../deploys/{id}`) and the rule
setting. A worker of an
earlier release refuses a project that uses the key
(`jobs.refresh.on_deploy: Extra inputs are not permitted`), so upgrade the workers before you
deploy one. A downgrade records each run with the trigger `deploy` as `api` (a service account
started it) or `manual`. See
[Start a job after each deploy](../how-to/run-a-job-on-a-schedule.md#start-a-job-after-each-deploy).

**Breaking for a REST client that reads every trigger kind:** the `triggers` of a job
(`GET .../jobs`, `GET .../jobs/{job}`, pause and resume) may now hold `{"kind": "deploy"}`, between
`schedule` and `on_demand`. The [Jobs reference](../reference/jobs.md#triggers) has always asked a
client to ignore a kind it does not know; the SDK of every release does, and this release's reads
it.

## Notes for 0.20.0

### Python tasks run in containers in the Compose bundle

The bundle gains two services, `launcher` and `egress`, and runs every Python task in a container
of its own (`LAKANA_RUNNER=docker` in `.env`). An existing bundle needs the new `compose.yaml`
and four `.env` lines (see [Upgrading](../how-to/deploy-with-compose.md#upgrading) on the Compose
page); Docker Engine 28 or later is required. Task containers sit outside the worker's memory
limit: budget `LAKANA_RUN__TASK_MEMORY` (2 GB) per worker on top of the workers' own. Builds reach
package indexes only through `egress`: a corporate proxy goes in `LAKANA_EGRESS_UPSTREAM_PROXY`,
and `LAKANA_RUN__HTTPS_PROXY` and `LAKANA_RUN__CA_BUNDLE` are refused with the docker runner, and
so is an `http://` `LAKANA_RUN__INDEX_URL` (the next release accepts `LAKANA_RUN__CA_BUNDLE` with
the docker runner: see
[The docker runner trusts a private certificate authority](#the-docker-runner-trusts-a-private-certificate-authority)). A registered package index on another port than 443
that has no credential, which builds of the local runner reached, is refused (403 from `egress`)
under the docker runner until [#301](https://github.com/lakana-labs/lakana/issues/301): give it a
credential or serve it on port 443.
`LAKANA_RUNNER=local` runs tasks as the worker's own processes again, as before, but the new
`compose.yaml` still starts `launcher` and `egress`: Docker Engine 28, the Docker socket and
`LAKANA_TASK_IMAGE` stay required, and the workers wait for the launcher (to drop both services,
edit `compose.yaml` by hand, see [Python assets](../how-to/deploy-with-compose.md#python-assets)).
Local mode is unchanged. What containers isolate and what they do not, every setting and every
message: [Run Python tasks in containers](../how-to/run-python-tasks-in-containers.md).

### A protected environment runs Python assets only in containers

A worker with `LAKANA_RUN__RUNNER=local` now fails a Python task of a protected environment at
once, with "environment 'prod' is protected, and this worker runs Python tasks without isolation
(LAKANA_RUN__RUNNER=local). …" (failure code `no_runtime`). Before you upgrade, give every worker
that takes pipeline work the docker runner, or a protected environment's Python assets stop
running. Local mode runs tasks without containers, so it can no longer run the Python assets of a
protected environment; unprotect it there (`lakana env unprotect`) if you rely on that. SQL assets
are not affected.

## Notes for 0.19.0

**Security fix: upgrade the server and every worker.** This release closes a way for a reader to
get around row filters and column masks; the security advisory published with the release has the
details.

### Queries run on DuckDB 2.0

**Breaking.** The worker runs every query, view, check and SQL asset on DuckDB 2.0 (a release
with long-term support, until at least October 2027) instead of DuckDB 1.5. The server, the CLI
and the SDK do not use DuckDB. Most SQL runs unchanged; the items below say what does not, and
what to write instead. Each refusal names its cause in the run's error message.

**Installing the worker**

- **Python 3.11 or newer, as before.** DuckDB 2.0 needs macOS 10.15 or newer (was 10.9) and, on
  x86_64 Linux, glibc 2.27 or newer (was 2.26). As before, there are no wheels for musl (Alpine
  Linux): run the worker from the container image or on a glibc distribution.
- **One more download for a worker installed with `pip`.** Each DuckDB release has its own build
  of the `httpfs` extension, so such a worker downloads it once more on its first query (from
  `extensions.duckdb.org`; see [What leaves the machine](what-leaves-the-machine.md)). The
  container image already contains it. On a machine without internet access, put the extension
  for DuckDB 2.0.0 into the worker's extension directory before the first query.

**SQL that behaves differently** (details in [SQL in queries](../reference/sql-in-queries.md))

- **Integer division and remainder by zero fail.** `x // 0` and `x % 0` returned `NULL`; now the
  query fails with "Division by zero in expression (...)". Write `TRY(x // y)`, or divide by
  `NULLIF(y, 0)`, where a divisor can be zero.
- **A column that is only `NULL` needs a type in a write.** `SELECT NULL AS x` into a table is
  refused with "Column 'x' is NULL without a type, which a Lakana table can't store; write
  `CAST(NULL AS <type>) AS x`, for example `CAST(NULL AS VARCHAR)`." (DuckDB 1.5 created an
  integer column.) Write the `CAST`. A read and a view are not affected.
- **A table function's alias is its value.** In `FROM generate_series(1, 3) i` (also `range`
  and `unnest`), `i` is now the number, not a struct with one field. `i.generate_series` keeps
  working; SQL that treated `i` as a struct, such as `i['generate_series']`, now fails: write `i`.
- **Equality on a column widened from `float` to `double`.** `price = 1.1` now matches only the
  rows written after the widening (before, it could also match older rows, depending on how the
  condition was written). Write a range, `price > 1.09 AND price < 1.11`, or
  `round(price, 2) = 1.1`, which match old and new rows alike; a row filter on such a column
  needs the range ([Filter rows](../how-to/filter-rows.md)).
- **Parquet files are checked more strictly.** DuckDB 2.0 refuses some Parquet files that 1.5
  read: files with inconsistent decimal or time columns or value counts. Files Lakana wrote read
  as before. A file another program wrote (an external table's raw files, or a commit through the
  Iceberg REST catalog) can now fail the read with DuckDB's message: write that data again with
  a current version of the program, or ask the table's owner to overwrite it.
- **Lambdas need no change.** Write `x -> x + 1`, `lambda x: x + 1` or `LAMBDA x : x + 1`;
  Lakana hands DuckDB `LAMBDA x : …`, the only form DuckDB 2.0 accepts, so queries, views and SQL
  assets written with `->` keep running. A JSON arrow as a function argument
  (`upper(j -> '$.a')`) stays a JSON extract. Write `list_apply` for `apply` and `list_reduce` for
  `reduce`, which Lakana cannot read with a lambda.
- **`~` still matches the whole text** in Lakana (DuckDB 2.0 alone made it a partial match); no
  change.

**What a query may do**

- **A `PIVOT` lists its values.** A `PIVOT` without an `IN` list is refused with "A PIVOT needs
  the values of its ON column listed". Write `PIVOT ... ON a IN ('x', 'y') USING ...`.
- **Refused functions.** DuckDB's internal functions (any name starting with `__`), the sequence
  functions `setval`, `nextval` and `currval`, `index_key` and `to_aggregate_state` are refused,
  and `stats()` stays refused. So are the functions that run or plan SQL given as a value
  (`json_serialize_plan`, and `postgres_execute` and `mysql_execute`, next to the `query` functions
  refused before). The sequence functions and `to_aggregate_state` say what the call
  does and "Remove the call; a query reads tables only." Remove the call; for a `__` function,
  write the SQL it stands for, such as `CAST` or `BETWEEN`.
- **`CONNECT BY` is refused.** A hierarchical query with `START WITH ... CONNECT BY` runs as a
  recursive query, which a submitted query may not use. Write it without hierarchical recursion,
  for example with one join per level ([SQL in queries](../reference/sql-in-queries.md)).
- **A query opens only the tables it reads**, in local mode too: any other file or address is
  refused with "the query tried to open a file or an address that is not one of the tables it
  reads." A query that read a file by its path never worked through the guard; nothing to do.

**Certificates of the object store**

- **The worker checks its certificate authorities at start-up.** If `AWS_CA_BUNDLE`,
  `SSL_CERT_FILE` or the system bundle names a missing or unreadable file, a file without PEM
  certificates, or one that also holds a private key, the worker stops with a message naming the
  variable and the file. Point the variable at your object store's certificate authority, or
  unset it ([Network settings](../reference/network-settings.md#object-store-certificates-for-queries)).
- **A store whose certificate cannot be verified fails at once.** Such a query failed as a
  temporary storage error and was retried; now it fails at once, not retried, with a message that
  names the store's host and port, the bundle, `AWS_CA_BUNDLE` / `SSL_CERT_FILE` and the network
  settings. A store that worked before is not affected.

## Notes for 0.18.0

### How much disk an instance uses, and a package cache that trims itself

`lakana env usage [ENV]` (REST `GET /api/v1/environments/{name}/usage`, SDK
`Client.environments.usage`) shows how much storage each environment's tables, dropped tables,
artifacts and code archives use, and the size of each worker's caches; `lakana worker list` has
a column `caches`. See [Disk use](../how-to/instance-health.md#disk-use).

- **Migration `0048`** adds nullable columns for the sizes of tables, code archives and worker caches,
  empty on every row, and changes no data.
- **The figures fill in after the upgrade.** The worker's hourly sweep measures up to 200 tables
  each time, so on a large instance the first sweeps leave some tables `unmeasured`. Code archives
  deployed before this release keep no size and stay `unmeasured`.
- **The workers trim uv's package download cache** (`uv/` in the `worker-cache` volume) above
  `LAKANA_WORKER__PACKAGE_CACHE_MAX_BYTES`, 10 GiB by default. A cache that is larger after the
  upgrade is trimmed at the workers' first sweep; packages downloaded within
  `LAKANA_WORKER__PACKAGE_CACHE_MIN_AGE_HOURS` (24) stay. Set the limit to `0` to keep the old
  behaviour (never trimmed).
- **The usage needs `MANAGE_ENVIRONMENT`** on the environment; the workers' caches, as
  `lakana worker list`, on the instance.
- **New log codes:** `package_cache_trimmed` and `package_cache_over_limit` ([Log events](../reference/log-events.md)).

### CI deploys without a stored secret

A GitHub Actions or GitLab CI job can now deploy with its OIDC ID token instead of a stored Lakana
token: `lakana deploy` exchanges it when the job sets `LAKANA_OIDC=github` or `LAKANA_OIDC=gitlab`,
under a CI trust rule an administrator creates once. `lakana whoami` and `Client.whoami()` show
what a CI token may do (`ci_token`), and `Client.from_ci_oidc` does the exchange in Python. See
[Deploy from GitHub Actions without a stored secret](../how-to/deploy-from-github-actions.md) and
[Deploy from GitLab CI without a stored secret](../how-to/deploy-from-gitlab-ci.md).

- **Migration `0047`** adds the tables `ci_trust_rules`, `ci_tokens` and `ci_oidc_jtis`, all
  empty, and a nullable `ci_token_id` to `deploy_runs`; it changes no rows.
- **Existing CI keeps working.** A workflow or pipeline that reads a stored token
  (`LAKANA_TOKEN`) needs no change.
- **`lakana init` writes the CI files without a stored token** by default now. For files that read
  a stored token, as before, pass `--ci-auth pat`.
- **Setting both is refused.** A job that sets `LAKANA_TOKEN` and `LAKANA_OIDC` (or
  `LAKANA_OIDC_TOKEN`) stops with exit 3 and a message naming both: remove one.

### A readiness route, and worker healthchecks that ask the database

The server answers `/readyz` (no sign-in): `200` when the catalog database, the storage of each
environment and at least one worker answer, `503` with the names of those that do not. See
[The health routes](../how-to/instance-health.md#the-health-routes).

- **A bundle made before this release keeps its old healthchecks.** The new `compose.yaml` gives
  each worker the healthcheck `lakana-worker healthcheck`, which fails when the worker of the
  container has not written its heartbeat to the database in the last minute, and gives `server`
  its own healthcheck on `/healthz`. Copy both from a fresh `compose.yaml` ([Upgrading](../how-to/deploy-with-compose.md#upgrading)).
  The old worker healthcheck keeps working; it only checks less.
- **A table read on a storage that cannot be reached says so.** A query fails with
  `The storage of environment 'dev' could not be reached, so no table was read.` instead of
  `Resolving the tables this query reads failed (OSError).`, and the server answers `503` (try
  again) where it answered `500`.

### Stable codes on the log lines worth an alert

The log lines an operator may want an alert for end with `event=<code>`, for example
`event=memory_stop`; every code is in [Log events](../reference/log-events.md). The wording of
the lines is unchanged; only the code is added at the end of the first line. A rule that matched
a whole line up to its end no longer matches: match the code instead. New lines: the worker logs
when it takes and loses the scheduler role (`scheduler_role_taken`, `scheduler_role_lost`) and,
with the role, when it ends the runs of a lost worker (`worker_lost`); the server logs when
`/readyz` turns to failing and back.

### A new environment's root cannot lie in another environment's files

`lakana env create` (and `POST /api/v1/environments`) now refuses a storage root at or inside
another environment's `managed/`, `raw/`, `artifacts/` or `_artifacts/` directory, a deleted
environment's too, and a root whose own such directory would hold another environment's root.
There each environment keeps files the other cannot tell from its own, so the clean-up kept both
environments' leftovers for ever. The refusal (422) names the other environment and a root to use
instead. Environments may still share a root, and one may still lie elsewhere in another's (prod
at `s3://bucket`, dev at `s3://bucket/dev`).

- **Existing environments are not changed.** One that already lies in such a place keeps working,
  and `lakana env orphaned-locations` keeps all its directories as before; its `kept_because` now
  says to move the environment to a root of its own.
- **Scripts that create environments** at such a root fail at that step: give the environment a
  root of its own, such as the one the message names.

### The root of the disk cannot hold an environment

A new environment's storage root may no longer be the root of the disk, `file:///`, in any
spelling (`file://`, `file:////`, `file://localhost/`): the refusal (422) suggests a directory,
such as `file:///data/lakana`. Lakana's storage read such a root as each process's working
directory, so the files of an environment created earlier at `file:///` were written, read and
cleaned up relative to wherever the server and the workers were started, not at `/`.

- **An environment created earlier at `file:///`** is left as it is; the table-location clean-up and
  `lakana env orphaned-locations` keep its table directories, while the sweeps of unreferenced code
  archives and artifact files still run, in the worker's working directory. Create a new environment on a directory,
  move the tables there (deploy the projects to it, or load the data again), and then delete the
  old environment.

### A storage root must be in the environment's storage scheme

`POST /api/v1/environments` (and `Client.environments.create`) now refuses a storage root whose
scheme is not the environment's storage scheme: a `file` environment needs a `file://` root, an
`s3` one an `s3://` root and an `abfs` one an `abfs://` root. The refusal (422) names both schemes
and a root to use, such as `file:///data/lakana`. A root reaches the storage of its own scheme, not
the one the request named: `local://` is each process's working directory and `memory://` the
process's memory, and a `file://` root sent as `s3` was quietly a local directory. `s3a://`,
`s3n://` and `abfss://` count as `s3` and `abfs`; the message names the spelling to use, as before.
`lakana env create` is not affected: it takes the scheme from the root. An `s3` or `abfs` root
must also start with a bucket or container: `s3://`, `s3:///data` and `abfs:///x` are refused
(422) with the shape to use, such as `s3://bucket/lakana`, because the storage took the first
directory, or `managed/` itself, for the bucket. Existing environments on such a root are not
changed. A root may not contain `::` (an fsspec chain such as `file:///data/lake::memory:/x`),
which the storage read as only the part before it; an environment created earlier with one is
refused at every use: create it again on a plain root.

- **Existing environments are not changed.** One whose root has a scheme Lakana does not support
  (`local://`, `memory://`, `gs://` and the like) could never be used: every query, deploy and
  clean-up of it fails with `Unsupported storage scheme`, and nothing of it was written. Create a
  new environment under another name on a supported root, and delete the old one with
  `lakana env delete`. The deleted one keeps its name and stays in the database: its storage
  cannot be reached to purge it, so the clean-up logs that it skipped it on each run. A later
  release adds `lakana env purge NAME --rows-only`, which removes it from the catalog and frees
  the name (see [Delete and restore an environment](../how-to/drop-and-restore-a-table.md#when-the-storage-of-a-deleted-environment-cannot-be-reached)).
- **Scripts that create environments** with a root in another scheme fail at that step: send the
  scheme of the root, or a root in the scheme you meant.

### An allowed webhook host can no longer reach loopback or cloud metadata addresses

A host on `LAKANA_WEBHOOK__ALLOW_HOSTS` used to skip every address check of the worker's webhook
client. It still may use `http`, any port and a private address (`10.0.0.0/8` and the like), but a
name that resolves to a loopback, link-local or cloud metadata address (`127.0.0.1`, `::1`,
`169.254.169.254`, `fd00:ec2::254`, `100.100.100.200`, or an IPv6 address that carries one) is now
refused, so a listed name whose DNS changes cannot point the worker at them. The deprecated IPv6
site-local range `fec0::/10` is now treated as private everywhere: a webhook URL or a CI OIDC
issuer's host that resolves there needs its name in `LAKANA_WEBHOOK__ALLOW_HOSTS` or
`LAKANA_CI_OIDC__ALLOW_HOSTS`.

- **Who is affected.** Only an instance whose `LAKANA_WEBHOOK__ALLOW_HOSTS` lists a name that
  resolves to such an address. Its notifications fail with `the webhook host is a loopback,
  link-local or cloud metadata address, which is refused even for a host in
  LAKANA_WEBHOOK__ALLOW_HOSTS …`; point the name at the chat server's own address instead.
- **A receiver on the worker's own machine** keeps working when the setting lists `localhost`
  itself and the webhook URL names `localhost`: that entry, and only it, may reach loopback.

## Notes for 0.17.0

### Fewer sign-in events in the audit log

A successful sign-in (`AUTHENTICATION_SUCCEEDED`) used to be written for every request. It is now
written once per token every 15 minutes, with the number of sign-ins left out since the previous
event in `detail.suppressed`, so a screen that refreshes itself no longer fills the audit log. A
token's first use is always recorded, and failed sign-ins are recorded as before. If you count
sign-in events, for example in a report, add up `detail.suppressed` as well, or set
`LAKANA_AUDIT__SIGN_IN_WINDOW_MINUTES=0` on the server to write one event per request as before.

### The first administrator's token is written to a file, never to the log

When the server has to create its first administrator and no token was supplied
(`LAKANA_BOOTSTRAP_PAT_KEY_ID` unset), it used to print the new token in a WARNING line of its
log, where anyone who could read the log (`docker compose logs`, a log shipper) found a working
administrator's token. It now writes the token to a new file and logs only the administrator's
name, the token's key id and the file's path.

- **New setting `LAKANA_BOOTSTRAP_TOKEN_FILE`**, with no default: the server has no data directory
  of its own to put the file in. The file is created with mode 0600, readable by the server's user
  only, and never overwritten: if it exists (or is a symlink), the server refuses to start; read
  it, sign in, and **delete it after use**.
- **Who is affected.** An instance that starts the server itself, outside the Compose bundle and
  `lakana server start --local`, without `LAKANA_BOOTSTRAP_PAT_KEY_ID`, and has no administrator
  yet (a new instance, or the recovery in [step 5 of "Delegation needs the ADMIN
  role"](#delegation-needs-the-admin-role)). It stops at start-up with a message that names the setting: set
  `LAKANA_BOOTSTRAP_TOKEN_FILE` to a path in a directory only the server's user can enter, or
  supply `LAKANA_BOOTSTRAP_PAT_KEY_ID` and `LAKANA_BOOTSTRAP_PAT_SECRET`. A running instance
  that already has an administrator is not affected. The Compose bundle and a local instance are
  not affected either: both supply the token themselves, and a local instance's later run that has
  to mint one writes `bootstrap-token` in its data directory.
- **A key id that is already taken now stops the start-up.** Before, the server made up a
  different token and logged it. Now it refuses and says so: use a key id never used before (a
  revoked token keeps its key id), or unset the key id and set `LAKANA_BOOTSTRAP_TOKEN_FILE`.
  Only the recovery with every administrator revoked reaches this; see the recovery steps below.

### Table locations are recorded, and a create that never finished is cleaned up

Migration `0042` adds the table `table_locations`: one record for the storage directory of each
managed table. The migration writes a record for every managed table that exists, with the
directory its metadata file lies in; external tables, views and artifacts get none. **Nothing is
deleted by the upgrade.**

From now on a create records its table's directory before it writes the first file. When a create
fails and Lakana cannot tell whether its commit landed, the files stay as before, and the error now
says that the worker's sweep removes them once it has proven that the commit did not land: after
the run that made the create has ended, or, for a create outside a run, after
`LAKANA_TABLES__ABANDONED_GRACE_HOURS` (new, 24 by default). A create known to have failed removes
its files at once, as before; one that lost a race for its name now removes its metadata file too.
The sweep runs with the others every `LAKANA_RUN__SWEEP_INTERVAL` seconds and never removes a table
that exists or a directory that has no record: directories that an earlier release left behind
(from a failed create, or from a drop) are only counted and reported in the worker's log, as
`<n> table directories under managed/ in the storage of environment <env> have no location record;
they are left alone.` `lakana env orphaned-locations` removes them on request (below). The audit log gains
`TABLE_LOCATION_ABANDONED` and `TABLE_PURGED`; see [The sweep](../how-to/deploy-with-compose.md#the-sweep).
Going back to the previous release drops the records and keeps every file.

### A dropped table's files are deleted after an undo period

**This changes what a drop does.** Until now a drop removed the table from the catalog and kept its
files for ever. From this release a drop of a managed table keeps its files for the undo period
(`LAKANA_TABLES__UNDO_DAYS`, new, 7 days by default), and then the worker's sweep deletes them: no
earlier than the end of the period, and no later than one sweep after it. Within the period
`lakana table undrop NAMESPACE.TABLE` restores the table with its data and with exactly the grants,
row filters and column masks the drop took away; `lakana table list NAMESPACE --dropped` shows what
can be restored and until when. `lakana table delete --purge`, the REST `?purge=true` and the Iceberg
REST `purgeRequested=true` make the files due at the next sweep, and no longer delete the current
metadata file in the request itself. An external table's files are never deleted. Every drop now
writes a `TABLE_DROPPED` audit event, and a restore `TABLE_UNDROPPED`. See
[Drop and restore a table](../how-to/drop-and-restore-a-table.md).

To keep a dropped table's data, restore it within the undo period, or set
`LAKANA_TABLES__UNDO_DAYS` higher on the server (up to 365) **before** you drop it: each drop
records the end of its own period. Migration `0043` adds two columns to `table_locations`; it
deletes nothing.

Tables dropped before this release have no undo period and are not deleted: their directories stay
and are counted in the worker's log as directories without a record; `lakana env orphaned-locations`
removes them on request (below). Going back to the previous release drops the records, as above, and keeps
every file; a table dropped in the meantime can no longer be restored.

### Tables can expire, and nothing does unless you say so

A table can now have a retention: `lakana table retention NAMESPACE.TABLE --days N` (or `--on` a
day, or `--never`), `--expire-after N` on `lakana table create` and on `lakana sql --into ... --mode
create`, and a retention for every table of an environment that sets none, `lakana env retention
ENV --days N`. The worker's sweep then drops a table once its retention has passed, as a drop with
an undo period of at least a day, so `lakana table undrop` restores it. Protected environments and
the tables a deployed project builds never expire. See [Let tables expire](../how-to/let-tables-expire.md).

**Nothing expires because of the upgrade.** Migration `0044` adds the retention columns to
`tables` and `environments`, empty on every row, which means no retention; it changes and deletes
nothing. Three settings are new: `LAKANA_TABLES__EXPIRY_WARNING_DAYS` (server, 7),
`LAKANA_TABLES__MAX_EXPIRIES_PER_SWEEP` (workers, 100), and the workers now read
`LAKANA_TABLES__UNDO_DAYS` too, so set it for the server and the workers alike if you changed it.
Going back to the previous release drops the columns: every retention is forgotten, and a table that
expired meanwhile can still be restored within its undo period.

### Deleting an environment deletes its tables' files after an undo period

**This changes what deleting an environment does.** Until now `lakana env delete` removed the
environment and everything in it from the catalog and kept every file for ever. From this release
it drops every managed table of the environment as `lakana table delete` drops one: the files stay
for the undo period (`LAKANA_TABLES__UNDO_DAYS`, 7 days by default), and then the worker's sweep
deletes them, no earlier than the end of the period and no later than one sweep after it. Until
then `lakana env restore ENV` brings the environment back with its tables, their data and the
grants, row filters and column masks the deletion took away, and `lakana env list --deleted` shows
until when. The environment's name stays taken meanwhile: creating an environment of that name is
refused until its files are deleted. `lakana env delete ENV --purge` makes the files due at the next
sweep; the sweep then also removes the environment. An external table's files are never deleted.
See [Delete and restore an environment](../how-to/drop-and-restore-a-table.md#delete-and-restore-an-environment).

- **To keep the data** of an environment you delete, restore it within the undo period, or set
  `LAKANA_TABLES__UNDO_DAYS` higher on the server and the workers **before** you delete it.
- **REST.** `DELETE /api/v1/environments/{name}` now answers 200 with the environment and its
  `deleted_at` and `purge_after` instead of 204 without a body, and takes `?purge=true`. New:
  `POST /api/v1/environments/{name}/restore` and `GET /api/v1/environments?deleted=true`.
  `EnvironmentOut` gains `deleted_at` and `purge_after`. The SDK's `environments.delete` returns the
  environment (`None` from an older server), and gains `purge`; `environments.restore` and
  `environments.list(deleted=True)` are new.
- **Who restores.** Deleting an environment revokes the grants given on it, so an environment admin
  who deleted one cannot restore it; an administrator of the instance can, and the restore gives
  those grants back.
- **Environments deleted before this release** left no trace in the catalog and kept every file;
  nothing changes for them. Their directories are counted in the worker's log as directories
  without a record; `lakana env orphaned-locations` removes them on request (below).

Migration `0045` adds five columns to `environments`, empty on every row: no environment is deleted
by the upgrade. Going back to the previous release drops the columns: an environment deleted
meanwhile shows up again without its tables, each of which stays a dropped table that `lakana table
undrop` restores within its undo period, as before.

### A storage root must be written the one way locations are compared

`lakana env create` (REST `POST /api/v1/environments`, SDK `environments.create`) now refuses a
storage root written in another spelling of a place, with 422 and a message that names the
spelling to use: an upper-case or alias scheme (`FILE://`, `s3a://`), a doubled slash anywhere
(`file:////data`, `s3://bucket//lake`), a `.` or `..` segment, a percent escape, or `*`, `?`, `[`,
`]`. One trailing slash is still accepted. Two spellings of one directory hide each other's files
from the checks that keep the clean-up from deleting what another environment uses.

Environments that already have such a root keep it. The clean-up never deletes files near one:
see [Clean up files left by older releases](../how-to/clean-up-files-left-by-older-releases.md).
**A location that starts with a doubled slash after the scheme (`file:////data/...`) no longer
counts as canonical**, as other doubled slashes did not already: the tables of an environment whose
root starts that way can no longer be read or maintained. Create a new environment with the
canonical root (`file:///data/...`; the same directory on a local disk) and load its tables
there again.

**A `file` root must be an absolute path with no host**: `file:///data/lake`, not `file://data/lake`
(read against each process's working directory) or `file://localhost/data/lake` (refused with
`file:///data/lake` as the spelling to use). Locations of that kind no longer count as canonical
either, so the tables of an existing environment with such a root can no longer be read; create one
with an absolute root and load them there again. The clean-up keeps every file on the local disk
while such an environment exists: delete it.

**A new table or namespace name may not contain `%`** (a storage may read `%41` as `A`, so two
names would share one directory); every other character is allowed except `.`, `/`, the unit
separator and a NUL byte. Existing names with `%` stay readable, listable, droppable and renamable
away, as dotted names do, and a project whose assets or checks name such a table still deploys.
Other names (jobs, checks, repositories, package indexes, artifacts) may still contain `%`. The clean-up compares their locations both as written and decoded, so
such a table keeps only the directory it names.

### Remove the table directories older releases left behind

Directories that earlier releases left under `managed/` without a record (tables dropped before
this release, creates that failed, environments deleted before this release) are kept by the
upgrade and by the sweep, and only counted in the worker's log. **Nothing is deleted unless you
ask.** When you want the space back, `lakana env orphaned-locations ENV` lists them for an
environment's storage root without deleting anything, and `lakana env orphaned-locations ENV
--delete` removes those whose newest file is older than `--older-than` (30 days by default), each
checked again under the sweep's lock first. It needs the admin role on the whole instance, accepts
a deleted environment, and records `ORPHANED_LOCATIONS_DELETED` in the audit log. REST: `GET
/api/v1/environments/{name}/orphaned-locations` and `POST
/api/v1/environments/{name}/orphaned-locations/delete`; SDK: `environments.orphaned_locations` and
`environments.delete_orphaned_locations`. If you restored the catalog from a backup, keep
`--older-than` above the backup's age: a table created after the backup is listed too. See
[Clean up files left by older releases](../how-to/clean-up-files-left-by-older-releases.md).

### Administrators no longer see other people's SQL text or column values in the audit log

**This changes what an administrator sees.** Until now everyone who could read the audit log
(`READ_AUDIT_LOG`, which the `ADMIN` role holds) saw the SQL text of every completed query in it.
From this release query text and column values in **someone else's** events need a new right,
`READ_QUERY_TEXT`, which no role holds, `ADMIN` included: the SQL text of a query
(`detail.sql_text` of `QUERY_COMPLETED`) and the watermark of an incremental write
(`detail.watermark` of `TABLE_WRITE`, the highest value of its key column). Without it
`sql_text` shows `{"sha256": ..., "length": ...}` of the text, and `watermark` shows
`{"hidden": true}`, with no hash: its values are few enough to guess from one. Your own events still show in full, and nothing
else in the log changes.

- **To see the text again**, an administrator grants the right by name, on the instance:
  `lakana grant create --kind INSTANCE --principal NAME --action READ_QUERY_TEXT`. The grant is
  in the audit log like every grant. A script that reads `sql_text` or `watermark` of other
  people's events through the SDK or REST needs its principal to hold it.
- **Reading the audit log is recorded.** A page of `lakana audit list` that shows other people's
  events, or a filter on someone else (`--principal-id`), writes one `ACTIVITY_VIEWED` event (view
  `audit_log`) per person and hour, like the query list of a manager. If that event cannot be
  written, the read is refused with 503. `LAKANA_VIEW_AUDIT__ENABLED=false` turns it off.
- **New setting `LAKANA_AUDIT__QUERY_TEXT`**, on the server and every worker: `full` (the default,
  as before), `hash` (only the SHA-256 and length) or `off` (no text). It applies to new events;
  events already written are not rewritten. An unknown value stops the start with a message that
  names the setting.

Migration `0046` adds an index to the audit log and changes no rows. Going back to the previous release shows the text to every reader of the log again;
events written with `hash` or `off` stay without it.

## Notes for 0.16.0

### Grants, principals and groups are listed in pages

`GET /api/v1/grants` takes every filter as optional now. Without one it returns every grant, where it
returned only the instance grants, 100 per page by default (`limit`, at most 200). The next page's
cursor is in the response header `X-Next-Cursor`, which is absent on the last page; the body stays a
JSON array. To list only the instance grants, keep the grants that have no environment. The principal
and group lists are paged the same way and come newest first (they had no set order before); `?q=` finds a name.
A script that reads one of these lists in one request reads only its first page now: pass `limit` and
follow `X-Next-Cursor`, or use the SDK's `iter()`. `lakana grant list`, `lakana principal list` and
`lakana group list` print a `More results: … --cursor X` line when there is more. See
[Access](../reference/access.md).

### A query that is passed by says so

Migration `0041` adds a nullable `query_passed_by_until` to `principals`; every row stays empty. When a
worker waits too long for the lock that serialises the start of one user's queries, it now writes
the time (30 seconds ahead) until which workers pass that user's ad-hoc queries by, and the query's
wait reason is the new `lock_timeout` instead of `starting`
([Why is it waiting?](../how-to/why-is-it-waiting.md)). Nothing is removed. Going back to the
previous release drops the column; that release keeps this in its workers' memory only.

### Every task failure has a code and a next step

Migration `0040` adds a nullable `failure_code` to `task_runs` and `task_attempts`. The rows that
exist stay as they are: a task that failed before the upgrade has no code, and the API shows it as
`unknown` (a display value that is never stored), with `error_message` unchanged. Every failure
after the upgrade stores one of the codes in [Why did it fail?](../reference/why-did-it-fail.md).
New: `failure` (`code`, `cause`, `next_step`) on each task and each attempt of the run routes, and
`failed_tasks` on a run; `lakana runs show` prints the code and the next step, `lakana run` prints
the next step of a task that fails. Nothing is removed: `error_message` stays as the detail. Going
back to the previous release drops the codes. A worker that is older than the server stores none,
so upgrade the workers together with the server.

### Search across tables, columns, runs and people

Migration `0039` adds the table `table_columns`, which search reads to find columns. It starts empty
and is written from now on in the transaction of every schema change (a created table, a commit, an
external table, a view). Tables that exist already get their columns from the worker's housekeeping
sweep, 50 tables per pass and one pass every `LAKANA_RUN__SWEEP_INTERVAL` seconds (3,600 by
default): 1,000 tables take about 20 hours, and a managed table's columns are read from its metadata
file in object storage. Until a table is filled in, search finds it by its name and description but
not by its columns. With `LAKANA_RUN__SWEEP_INTERVAL=0` the sweep never runs; a schema change fills
in that table. New: `GET /api/v1/environments/{env}/search`, `lakana search` and `client.search`;
nothing is removed. See [Search](../reference/search.md) and [Find a table](../how-to/find-a-table.md).
Going back to the previous release drops the stored columns.

### Table health: the numbers of a table, and who reads it

Migration `0038` adds the table `table_reads`. It starts empty: the worker counts the reads of the
queries that complete from now on, so `lakana table health` shows readers only for queries run after
the upgrade. Reads are kept for 90 days and shown over 30 by default; an administrator changes both
with `LAKANA_TABLE_READS__KEEP_DAYS` and `LAKANA_TABLE_READS__DEFAULT_DAYS` (the server and every
worker read them). The JSON of a table gains `last_write_at`, `row_count`, `size_bytes` and
`file_count`; nothing is removed. A new route and command show the rest; see
[Table health](../reference/table-health.md). A Python task reads its inputs through the query
API, so its reads count too. Going back to the previous release drops the counts.

### Tables and columns have descriptions

Migration `0037` adds the two texts of a description to `tables` and a table `column_descriptions`.
Nothing is shown until the next deploy: it publishes each asset's `description:` and `columns:` onto
the tables that already exist. A description set with `lakana table describe` is shown instead of the
project's text and a deploy never replaces it; see [Describe a table](../how-to/describe-a-table.md).
Going back to the previous release drops the descriptions, edits included. The JSON of a table
and of each column gains `description` and `description_source`; nothing is removed. A table created
through the API now records its creator as its owner, which is what lets the creator describe it.

### Row filters and column masks are type-checked when they are created

A row filter or column mask is now checked against the table's columns, as they are when you
create it, and refused if it would need Lakana to convert a value: a text column compared with a
number (`code = 5`), two columns of different types, a column that is not boolean used as a
condition, a comparison with `NULL`, or a mask whose type differs from its column's (`0` on a text
column). The message names the column, both types and what to write, for example "`code` is text;
compare it with '5', not 5." A comparison of numbers is accepted only when the engine's conversion
cannot fail: a literal must fit the column exactly (an integer column takes whole numbers in its
range, `decimal(p,s)` at most `s` decimal places and `p - s` digits, `float` and `double` finite
numbers), and two columns must be both integers, both `float`/`double`, or decimals of one
precision and scale. A `timestamptz` column compares only with another `timestamptz` column. A
date or timestamp is written as a typed literal (`DATE '2026-01-01'`), which is new and checked at
creation. A column mask is now cast to its column's declared type when it is read, so a reader gets
the column's own type (a `0` on a `long` column is a `BIGINT`), and a mask is accepted only when
every value fits; a value that stops fitting later (the column the mask reads was widened) reads
as `NULL`. The check and the cast apply to Iceberg tables and to external tables of Parquet files (checked
against the types stored for the table: `int64`, `date32[day]`, `decimal128(10, 2)`,
`large_string`, ...). A Parquet timestamp in seconds, milliseconds or microseconds is a `timestamp`; a nanosecond one compares only with a literal inside 1677-09-21 to 2262-04-11 and its masks are not type-checked. Filters and masks on external tables of CSV or JSON files are checked against the
SQL subset only, as before, and their masks are stored as not type-checked, because the types stored
for such a table are only a guess from one sample file. See [Show some people
only some rows](../how-to/filter-rows.md#an-expression-must-not-fail-on-any-stored-value) and
[Mask a column for some people](../how-to/mask-a-column.md#an-expression-must-not-fail-on-any-stored-value).

Filters and masks that already exist are **not** checked again and are **unchanged**. Migration
`0036` marks every existing mask as not type-checked, and a read gives its value exactly as it
did before; only a mask created from this release on is checked and cast to its column's type. To
get the check and the type-keeping cast for an existing mask, create it again with the same command
(`lakana column-mask create ...`) and then revoke the old one. A filter or mask that compares
across types, or a mask of another type than its column, still fails every query it covers or
gives the reader another type, as it did before; the failing ones show the message "The query
failed on a value it could not convert or compute, under a row filter or column mask on ...". To
find them, as an administrator:

1. List them: `lakana row-filter list` and `lakana column-mask list` (`--env`, `--principal` or
   `--group` narrow the list). Each row shows the table and the `expression`, and for a mask the
   column.
2. Read the columns and their types of each table named: `lakana table get NAMESPACE.TABLE`.
3. Look for a comparison (`=`, `<>`, `<`, `<=`, `>`, `>=`) of a text column with a number or of
   two columns of different types, for a column that stands alone as a condition and is not
   boolean, for `-column`, for a comparison with `NULL`, and for a mask whose value is of another
   type than its column (a number on a text column, text on a number column, `0` on a `date`).
4. Create the corrected filter or mask, then revoke the old one (the order matters: until the new
   one exists, revoking the old one shows the real values).

A script or a deploy that creates a filter or mask with such an expression now fails at the
creation, with the message above; fix the expression there.

### Errors on reads under a row filter or column mask

Errors on reads under a row filter or column mask always show the fixed message, whatever the class of the database's error. Binder, catalog and parser errors, which used to keep their text, now show it too, and so do storage, network and memory errors (they keep their kind, so a retry and the memory handling are unchanged), the wording for a file that stores a column in another type, and the diagnosis of a view that no longer plans. A database out-of-memory error shows the fixed message followed by the advice to read less or raise the memory limit. Cancellations, time limits, the memory stop of the worker and a query process ended from outside keep Lakana's own wording. A misspelled column or function in your own query on such a table is told the same way: run the query against a table that has no filter or mask, or check the names with `lakana table get`.

## Notes for 0.15.0

### A database check on a secret's use

Migration `0035` runs automatically (see step 3 of [What every upgrade
asks](#what-every-upgrade-asks)). It adds a check to the `secrets` table: a secret is unbound,
bound to its own environment, or bound to a package index or repository with that entry's id, and
nothing else. Lakana never wrote anything else, so no secret should break it. If one does (a
secret edited by hand in the database), the migration stops before it changes anything and names
the secret ids; bind each of them again with `lakana secret bind` on the release you are
upgrading from, and run the upgrade again. The migration never rewrites a binding itself.

A change of an index's or a repository's URL or credential that races its removal now answers
"not found" (404) in local mode, as it already did elsewhere, instead of a server error.

### Changing storage options needs the right to manage secrets

While an environment has a storage secret, `lakana env set-storage --option` (the storage options,
such as `s3.endpoint`) now also needs `MANAGE_SECRET` in that environment, as binding a secret
does; before, `MANAGE_ENVIRONMENT` was enough, and the secret could be sent to another endpoint.
This affects someone who holds `MANAGE_ENVIRONMENT` but not `MANAGE_SECRET` (the `ADMIN` role has
both): the command is now refused and audited, and says who can run it. Environments without a
storage secret, and options sent unchanged, behave as before.

In the Compose bundle, the set-up attaches the SeaweedFS secret to `dev` only together with the
bundle's own storage options, in one step. A `dev` at the bundle's storage root that has no
storage secret therefore gets its storage options set to the bundle's when the stack starts, and
the set-up prints a line saying so. Change them again afterwards with `lakana env set-storage`
(which then needs `MANAGE_SECRET`, see above).

### A commit's manifests are limited to 64 MiB

No migration. The check that every data file of an Iceberg REST catalog commit has field ids
reads the commit's manifest list and manifests whole. It now refuses a commit one of whose
manifest files is larger than 64 MiB, before reading it, and the reading counts towards the same
60 seconds as the footers
([the refusal](../reference/checks.md#when-a-commit-through-the-iceberg-rest-catalog-is-refused)).
Split such a commit into smaller ones, so that each manifest lists fewer data files; a manifest of
64 MiB lists far more than the 2,000 files a commit may add. The database connection is also given
back while the files are checked, so several large commits no longer hold up other writers.

## Notes for 0.14.0

### The project moved to the lakana-labs organisation

The repository is now `https://github.com/lakana-labs/lakana`, and new images are published as
`ghcr.io/lakana-labs/lakana`. Old links to `github.com/chrschy/lakana` still lead to the new place.
The old images under `ghcr.io/chrschy/lakana` stay where they are but get no new versions.

A Compose bundle that an earlier `lakana bundle init` wrote names the old image in its `.env`
(`LAKANA_IMAGE=ghcr.io/chrschy/lakana:<version>`). Before you pull, change it to
`LAKANA_IMAGE=ghcr.io/lakana-labs/lakana:<new version>` and upgrade as in
[Upgrading](../how-to/deploy-with-compose.md#upgrading). A bundle
that this release writes already names the new image.

### Compose bundle: SeaweedFS moves behind an S3 gateway

The bundle's `compose.yaml` now runs SeaweedFS as two containers, `seaweedfs-core` and the S3
gateway `seaweedfs`, on separate networks, so the worker cannot reach SeaweedFS's unauthenticated
internal HTTP APIs (#14). The endpoint `http://seaweedfs:8333` and the S3 keys do not change. An
existing deployment keeps its old file until you replace it:

1. Get the new `compose.yaml` the way [Upgrading](../how-to/deploy-with-compose.md#upgrading)
   describes (`lakana --profile upgrade-check bundle init ...`, then
   `lakana profile remove upgrade-check --yes`). Replace your `compose.yaml` with the new one and
   carry over any lines you added, usually under `x-lakana-env`. Keep your `.env`.
2. `docker compose down`. The volumes stay. This matters: the old `seaweedfs` is a full
   `weed server` on the `seaweed` volume, and it must stop before `seaweedfs-core` starts on the same volume.
3. `docker compose up -d --wait`.

Your data stays. The volumes (`pgdata`, `seaweed`, `worker-cache`) keep their names and
contents; `seaweedfs-core` mounts the same `seaweed` volume. Expect a minute of downtime while
SeaweedFS restarts.

### A secret is bound to one use

Migration `0034` runs automatically (see step 3 of [What every upgrade
asks](#what-every-upgrade-asks)). A secret now has one use: a package index, a
repository, or its own environment (its storage and its webhooks), and Lakana
refuses it for anything else. Only someone who may manage secrets (the `ADMIN` role) binds a
secret. A person who may only register indexes or repositories can name a secret that is already
bound to that same entry, and nothing else.

The migration binds a secret only when exactly one package index or repository names it and its
environment does not use it for storage or for a webhook (delivered, or in any deployed project
version). It leaves unbound every secret that its environment uses and every secret that several
entries name. The only webhook it cannot see is one in a `lakana.yaml` that was never deployed,
and such a webhook never runs.

An unbound secret keeps serving its environment's storage and webhooks. An index or a
repository that names it is refused until someone who manages secrets binds it, and the message
gives the command. A secret that is both a webhook secret and an index credential stays unbound:
bind it to its use, or give each its own secret.

**One secret per entry.** A secret serves one index or repository. Where several indexes or
repositories shared one credential (one token named by several repositories, say), create one
secret per entry (the same value is fine) and point each entry at its own:
`lakana secret create NEW --env ENV --repository REPO --values-stdin`, then
`lakana repo update REPO --credential-secret NEW` (`--index INDEX` and `lakana index update
INDEX` for an index). Until then every entry but one is refused, and the message gives these
two commands.

A secret stays unbound when several entries name it, because then its use is unknown, or when
its environment uses it, because binding it to an index would stop it serving storage or
webhooks. After you upgrade, an administrator lists the secrets of each environment and binds
what shows no use. Check the URLs in `lakana index list` and `lakana repo list` first, because
binding approves the URL the entry has at that moment (the command prints it, and the audit log
keeps it). Then bind credentials of an index or a repository with `--index` or `--repository`;
storage and webhook secrets with `--own-env`, so that nobody's naming can claim them. A secret
bound to an index stops serving storage and webhooks, so bind a secret to an index only when
it is that index's credential.

<!-- not tested: needs an upgraded instance, and ENV, NAME, INDEX and REPO are placeholders -->
```bash
lakana secret list --env ENV
lakana index list
lakana repo list
lakana secret bind NAME --env ENV --index INDEX
lakana secret bind NAME --env ENV --repository REPO
lakana secret bind NAME --env ENV --own-env
```

A new URL for an index or a repository with a bound secret needs the right to manage secrets in
that secret's environment, because the URL is where the secret goes.

## Notes for 0.13.0

### Iceberg tables are read by field id

Migration `0033` runs automatically (see below). Lakana reads the data files of an Iceberg table by the field id of each column, as
the Iceberg specification requires. After a schema change, an added column reads as NULL in older
rows, a renamed column keeps its data, a column dropped and added again under its name is a new
column (a type change through `evolve_schema` is one too: its older rows read as NULL), and a
widened column reads in its new type. Queries, row filters and column masks that
failed after such a change (``The data files of `TABLE` do not all have the column ...``) now
run; that message remains only for raw-zone (external) tables. A field inside a struct, list or
map column is read by name: after one was renamed, or dropped and added again, reads of the
table are refused with ``'TABLE' cannot be read: the field ...`` until its rows are written
again. A table with a column of a type Lakana cannot read yet (nanosecond timestamps, `unknown`, the
geospatial types of format version 3) is refused as a whole: ``'TABLE' has the column 'x' of type
..., which Lakana cannot read yet.`` Store the column as another type. A filter on a float column
widened to double still needs a range
([Show some people only some rows](../how-to/filter-rows.md#columns-of-a-table-made-outside-lakana)).

Row filters and column masks are bound to a column name, while a table is read by field id, so a
rename could leave a policy on another column. From this release a read is refused, and nothing is
shown, when a column was renamed or replaced (dropped and added again, also by a type change
through `evolve_schema`) since the policy was created, and the old or the new name is one the
policy uses:
`` `TABLE` has a row filter or column mask that uses column `COLUMN`, and a column was renamed or replaced since the policy was created ...``
Each policy now records the table schema it was created against. A policy of an earlier release
records none and is judged against every schema the table has had, so after the upgrade a table whose
policy column was renamed or replaced at any time is refused until an administrator creates the
policy again for the column it is meant for and revokes the old one. Before you upgrade, list the
row filters and column masks (the `list` subcommand of `lakana row-filter` and of
`lakana column-mask`) and look for tables whose columns were renamed or retyped since the policy
was made. The order after a rename is: rename, create the policy for the new name, revoke the old
one. Reads are refused until the old one is revoked, and nothing shows in clear at any step
([Mask a column](../how-to/mask-a-column.md#after-a-rename),
[Show some people only some rows](../how-to/filter-rows.md#after-a-rename)). Migration `0033` adds
a column `schema_id` to the tables of row filters and column masks.

From this release on, a commit through the Iceberg REST catalog that adds a data file without
field ids, for example one registered with pyiceberg's `add_files`, is refused and nothing is
applied ([the refusal](../reference/checks.md#when-a-commit-through-the-iceberg-rest-catalog-is-refused)).
Write the files with a client that sets field ids: pyiceberg's `append` and `overwrite` do, and
Lakana's own writes always do. A commit may add at most 2,000 data files, and the check has 60
seconds; split a larger load into several commits. Files that other Iceberg clients committed
before this release are not checked. If such a file lacks field ids, every column of it reads
as NULL, with no error. Ask the owner of the table to write its rows again, with Lakana
(`replace`) or with a client that writes field ids. Field ids that match no column of the table
read as NULL as well.

### A query that changes data is refused wherever the statement sits

No migration. A query, an asset, a check or a view whose SQL holds `INSERT`, `UPDATE`,
`DELETE`, `MERGE`, `COPY`, `CREATE`, `DROP`, `ATTACH`, `SET` or another statement that is not a
read is refused also when the statement sits inside a CTE or a subquery:
``A query reads data and cannot change it: `DELETE` is not allowed, also not inside a CTE or
subquery.`` DuckDB 1.5 rejects these shapes itself; the next major DuckDB release runs them, so
Lakana refuses them first. A query may not call `getvariable` either.

`DESCRIBE`, `SUMMARIZE`, `SHOW` and `SELECT ... INTO` are refused in a query too, also inside
a subquery or a CTE (`SELECT * FROM (SUMMARIZE t)` no longer works). `DESCRIBE`, `SUMMARIZE`
and `SHOW` were never allowed as the whole statement; `SELECT ... INTO` is now refused there
too. To get the numbers, use an aggregate query (`SELECT count(*), min(x), max(x) FROM t`) and
read the column list from the result.

### Errors under a row filter or column mask

No migration. A query that reads a table under a row filter or column mask no longer shows the
database's text for a failure, except binder, catalog and parser errors: the run's error, and a check's error, hold one fixed message that names
the table and does not show the value. Cancellations, time limits and memory errors, and errors on a table with no filter or mask, keep their text.

## Notes for 0.12.1

### Columns can be qualified with the table's name

No migration. `SELECT orders.id FROM gold.orders`, `gold.orders.id` and `o.id` after
`FROM gold.orders AS o` now work, also under a row filter or column mask; before, they failed with a
message about a read called `__lakana_...`. The table's own name serves as the alias only when no
other table, alias, CTE, derived table or view of the query has that name. The full name
(`gold.orders.id`) works in the level of the query that reads the table; inside a subquery, a CTE,
a derived table or a `LATERAL` join write `orders.id` or give the table an alias. When two
tables share a name (`gold.orders JOIN silver.orders`, or a subquery over `silver.orders`
inside a query over `gold.orders`), nothing changes: the query runs as before, and a column qualified with that name
fails in the database as before. Give each table an alias.

## Notes for 0.12.0

This release changed a lot: who may hand out access, which package sources a project may
use, how a query runs, what happens to a query or a deploy whose worker is gone, which work a
worker takes and how many ad-hoc queries one user runs at once, how snapshots are expired, and
that a project can state in SQL what must be true of its tables. Read every part below. Run the
migrations as always: `0020` is new, it creates the table of registered
package indexes and widens the `action` column of the grants table; `0021` adds one column to the
table of query runs; `0022` adds the table of workers, a column to the query runs and to the
deploy runs, and two indexes; `0023` adds one column to the table of workers; `0024` adds the table of check results and
a few columns to the tables, query runs, task runs and deploy runs; `0025` adds three columns to the table of tables
(the mark of a table that keeps data after a failed check); `0026` adds one column to the table of query runs
(the check result whose rows a query shows).

### Snapshots are expired with `lakana table maintain`

**This is a breaking change for Iceberg clients.** A commit through the Iceberg REST catalog can no
longer remove snapshots, remove schemas or partition specs, or remove or set a ref named
`lakana-check-failed-*`. It is refused with 403 for every caller, an administrator included, and a
PyIceberg job, or one from another engine, that expires snapshots now gets that 403. It also cannot assign another UUID
to a table (422). Expiring snapshots was possible for anyone who could write a table, and it could take the
snapshot that a running task or a kept tag still needs. If a job from another engine or a PyIceberg script
expires snapshots on a Lakana table, change it to run `lakana table maintain` instead (see
[`lakana table maintain`](../reference/checks.md#lakana-table-maintain)). Removing a branch or a
tag of your own is unchanged.

Two more changes of the same kind. A caller without `READ_TABLE` can no longer make an earlier
schema, partition spec or sort order of a table current; it can still add a new one and make that
one current. **A task token that no task owns (one made by hand over REST) can no longer run
`lakana check rows`**, and it is refused the read of a table kept after a failed check, like a
pipeline task: read with your own token. See [When a commit through the Iceberg REST
catalog is refused](../reference/checks.md#when-a-commit-through-the-iceberg-rest-catalog-is-refused).

### A deployed snapshot is a project version

<!-- old-name -->

What a deploy records for one commit in one environment is now called a *project version*. It was
called a job version. The word *job* is now free for a named entry in `lakana.yaml` that you can
start by hand, through the API or on a schedule. Nothing is migrated, and the database tables keep
their names. The old names are gone with no alias, so change these where you use them:

| Where | Before | Now |
|---|---|---|
| Command line | `lakana job-version show ID` | `lakana project-version show ID` |
| REST route | `GET /api/v1/environments/{env}/job-versions/{id}` | `GET /api/v1/environments/{env}/project-versions/{id}` |
| Python SDK | `client.job_versions.get(...)`, which returns `JobVersion` | `client.project_versions.get(...)`, which returns `ProjectVersion` |
| JSON field | `job_version_id` | `project_version_id` |
| JSON field | `rollback_to_job_version_id` | `rollback_to_project_version_id` |

The JSON fields are in the answers of `deploys`, `deployments`, runs and artifact versions, and in
the SDK objects built from them. The `detail` of the audit events `RUN_STARTED`, `DEPLOYED`,
`DEPLOY_DRY_RUN`, `ROLLED_BACK`, `UNDEPLOYED` and `CODE_INTEGRITY_FAILED` uses
`project_version_id` for events written from this release on. Events written earlier keep the old
key (`job_version_id`), so a script that reads both has to accept both.

<!-- /old-name -->

### Jobs and the triggers that start them

A project can declare **jobs** in `lakana.yaml` and give them a cron schedule in a time zone; a
job also starts by hand or through the API. Nothing is required of a project that declares none.
See [Run a job on a schedule](../how-to/run-a-job-on-a-schedule.md).

- **Migration `0028`** adds columns to `runs` and to `deploy_runs` and two tables, `job_schedules`
  and `job_fires`. Run the migrations as always. A project version that declares jobs has manifest
  version 5. The packages now depend on `tzdata`, the one source of time zone rules, so a slim
  container needs no system time zone database.
- **A schedule needs a run principal.** After the first deploy that declares a schedule, bind a
  service account with `lakana deployments set-run-as`, or the job shows `no run principal` and
  does not run. The deploy warns about it.
- **A project with jobs needs workers of this release.** Upgrade every worker before the first
  deploy that declares `jobs:`. A worker of the earlier release refuses the runs of such a project
  version (manifest version 5), and while a worker of the earlier release leads the scheduler it
  neither fires schedules nor starts waiting starts, although the new server accepts the start
  and answers `202`.
- **New REST routes**, all under `/api/v1/environments/{env}`:
  `GET /jobs`, `POST /jobs/{job}/runs` (201 with the run, 202 with the waiting start),
  `POST /jobs/{job}/pause` and `POST /jobs/{job}/resume`. Starting needs `RUN`; pausing and
  resuming need `DEPLOY` in that environment; the list shows every job of the environment to
  anyone who may read it (`READ_ENVIRONMENT`).
- **New fields of a run** (`runs list|show`, `GET /runs`): `job` (null for an ad-hoc `lakana
  run`), `trigger` (`schedule`, `api` or `manual`; null for an ad-hoc run), `scheduled_for` and
  `missed`. Runs written before the upgrade have null, null, null and 0.
- **New audit events:** `JOB_PAUSED`, `JOB_RESUMED`, `JOB_START_WAITING` (a start parked behind
  the active run) and `JOB_START_DROPPED` (a start that could not begin; its `reason` says why).
  `RUN_STARTED` gains the fields `job`, `trigger`, `scheduled_for`, `missed` and `merged` in its
  `detail`. Events written earlier do not have them.
- **New deploy output:** `Jobs:` in the diff of a deploy and a dry run (`jobs_added`,
  `jobs_removed`, `jobs_changed` in `diff` of `--output json`) and the deploy warnings of
  [the how-to](../how-to/run-a-job-on-a-schedule.md#the-warnings-of-a-deploy).
- **New command:** `lakana job list|run|pause|resume`.

### Notifications for jobs

A job can name a webhook in `lakana.yaml` (`notify:`) and get a message when a run fails and when
the job works again. Nothing is required of a project that declares none. See
[Get told when a job fails](../how-to/get-told-when-a-job-fails.md).

- **Migration `0029`** adds the table `notification_deliveries`, the queue and the record of the
  messages. Run the migrations as always.
- **A project with `notify:` needs workers of this release.** Upgrade every worker before the
  first deploy that declares `notify:`. A project version in which a job has `notify:` has manifest
  version 6, and a worker of the earlier release refuses its runs.
- **The worker depends on `httpx`** (a new dependency, permissively licensed), which sends the
  messages. A container image has it; a worker installed with `pip` gets it with the package.
- **New settings, on the worker:** `LAKANA_WEBHOOK__ALLOW_HOSTS`, `LAKANA_WEBHOOK__PROXY` and
  `LAKANA_WEBHOOK__CA_BUNDLE`, and `LAKANA_WORKER__NOTIFICATIONS` (on by default). A worker without
  a usable `LAKANA_SECRETS__MASTER_KEY` sends no notifications. See
  [Webhook network settings](../reference/network-settings.md#webhook-network-settings).
- **Without a setting, the worker sends only to a public `https` address on port 443.** If your
  chat server is inside your network, an operator has to allow its name.
- **New audit events:** `NOTIFICATION_FAILED` (a delivery gave up; its `detail` has the run, the
  job, the event and the reason) and `NOTIFICATION_TESTED` (someone ran `lakana job notify-test`).
- **New REST routes**, under `/api/v1/environments/{env}`: `POST /jobs/{job}/notify-test` (202;
  needs `DEPLOY`) and `GET /notifications/{id}` (needs `DEPLOY`, `RUN` or `READ_ENVIRONMENT` in
  the environment). Whoever may read a run sees its notifications in the run itself.
- **New field of a run** (`runs show`, `GET /runs/{id}`): `notifications`, a list with the delivery
  id, the event, the state, the attempts and a short result. It is empty for runs written before
  the upgrade.
- **New deploy warning:** a job that notifies through a secret that does not exist in the
  environment, or is revoked, still deploys; the warning names the job and the secret (see
  [the warnings of a deploy](../how-to/run-a-job-on-a-schedule.md#the-warnings-of-a-deploy)).
- **`notify` is part of a job's entry in the diff:** a deploy that adds, changes or removes a
  job's `notify:` lists the job under `jobs_changed` (`Jobs:` in the output of a deploy and a dry
  run).
- **An unreadable `LAKANA_WEBHOOK__CA_BUNDLE` stops the worker at start**, like the other CA
  bundles; fix the path before you start it.
- **`LAKANA_WEBHOOK__*` must be the same on every worker that delivers.** A worker without the
  allow-list refuses an internal address for good, so a delivery it claims first fails for that
  reason.
- **New commands:** `lakana job notify-test NAME` and `lakana job notification ID`.

### A cancel or a memory stop after a write sets the table back

A worker that stops itself for memory, or sees you cancel the run, after a task with checks wrote
its table no longer ends the task with the unchecked rows in the table. It hands the task back
(the wait reason `setting_back`), the next free worker sets the table back, and the task then
ends with the message of the stop or `The run was cancelled.` followed by what became of the
table. Before, only a worker that was lost got this. A run you cancel now ends only once a
pipeline worker has done it. See [A worker that is lost](../how-to/check-your-data.md#a-worker-that-is-lost).

### A task that ends because its run was cancelled says so in the run's words

A task that ends because you cancelled its run now reads `The run was cancelled.`, where it read
`The query was cancelled.` (the text for a query) or nothing at all, whether its worker stopped it,
the scheduler cancelled it while it waited, or a worker set its table back. A run that the
platform stopped because another task failed its code integrity check reads `The run was stopped
because another task failed its code integrity check.` instead, because nobody cancelled it. The
sentence about the table (`The table was set back to before this task ran.`) follows either text.
A Python task that is stopped this way reads the same, where it read `stopped: cancelled`. A
script that matches the old text on a task's message needs the new one. A query that you cancel
outside a run keeps `The query was cancelled.`

### An Iceberg commit cannot add a partition spec or sort order under a taken id

A commit through the Iceberg REST catalog that adds a partition spec or a sort order under an id
the table already has is now refused (422) for every caller, as a schema under a taken id already
was. Before, one whose content was identical went through. The refusal text says to load the table
again and repeat the change; loading needs `READ_TABLE`. A client that evolves the spec the normal
way (PyIceberg, for example) picks a new id, or makes the existing spec the default without adding it,
and is not affected. The refusal of removing schemas and partition specs now says why: Lakana keeps
every schema, partition spec and sort order a table has had. See
[the messages of a commit](../reference/checks.md#sdk-and-rest).

### A table that is kept after a check that could not run

Migration `0030` adds one column to `tables`; the migrations run before the server starts, as for
every upgrade. A table that carries the mark of a failed `keep` check and is built again, while its
`keep` check cannot run because it reads a table of another project that is kept, now moves its
mark to the new run, and `lakana table get` says that it holds data no check could run on. Before,
the mark kept naming the earlier run and check. Readers stay refused until the table passes its
checks. See [the rules of the mark](../reference/checks.md#the-rules).

### A set-back puts a kept table's earlier mark back

Migration `0031` adds two columns to `tables`; the migrations run before the server starts, as for
every upgrade. A kept table now remembers the marks it carried before its current one. When the
data the mark names is set back (a later run's `keep` failure moved the mark, and then that run
was cancelled before its failure was recorded, or its checks ran again and a `block` check failed),
the table takes the earlier mark back in the same step, when the table is set back to the data that
mark was a verdict on, and `lakana table get` names the run whose data the table holds again; if that
data had passed its checks, the table has no mark and tasks may read it. Before, the mark kept
naming the run whose data was gone. A table that was already kept when you upgrade has no
remembered marks: when its data is set back it gets a mark that says its checks are not known (see
the next section), and readers stay refused until the table passes its checks; build it again to
clear it. A script that reads `TABLE_ROLLED_BACK` events sees the new `kept_restored` key on such a
set-back. See [the rules of the mark](../reference/checks.md#the-rules).

### A set-back after another run's check no longer lets readers in

Migration `0032` adds one column to `tables`; the migrations run before the server starts, as for
every upgrade. A kept table whose mark was cleared by the check of another run, and whose data was
then set back to the earlier data that had failed its checks, used to carry no mark, so readers were
let in. Now a clear keeps the mark it removed, and a set-back to data that the table's current
verdict does not describe takes back the state that data had; when there is none (the history ran
out, or the table was marked before the history existed) the table gets a mark that reads `Set back
to data whose checks are not known`. Tasks are refused it like any mark, and the next passing checks
clear it: build the table again in the project that builds it. A script that reads
`TABLE_ROLLED_BACK` events sees `kept_unknown: true` on such a set-back, and `kept_not_restored` only
on a first build that kept its mark. See [the rules of the mark](../reference/checks.md#the-rules).

### A row filter is checked when it is created

No migration. Creating a row filter now refuses a column written with a qualifier
(`read_parquet.region`, `t.region`: write `region`) and a column the table does not have, as
creating a column mask already refused a column the table lacks. Names are compared without
regard to letter case, and a column written as a struct field (`address.country`) is refused with a
message of its own. Creating a column mask now refuses a qualified column in its expression the
same way. To read the table's columns, creating a filter that reads a column now needs
`READ_TABLE` on the table as well as `MANAGE_POLICY` (the `ADMIN` role has both). Create the table
with its columns first (`lakana table create NAMESPACE.TABLE --column NAME:TYPE`), then its filters and masks, then
write data or grant `READ_TABLE`: a table created with columns has a schema before any data, so
the filter can be created at once, and no row is readable unfiltered in between. A filter that
reads no column (`has_group('staff')`) is not affected. Filters and masks stored before the upgrade
are not looked at again: they keep applying as they did, and one that names a column the table no longer has still makes
every read of the table by its person fail instead of showing unfiltered rows. See
[Show some people only some rows](../how-to/filter-rows.md).

### Clearer messages when a read under a policy fails

No migration. Three raw database errors now read as Lakana's own sentences, and nothing is
newly refused or newly allowed:

1. **A table that gained a column leaves older data files without it.** Every read under a row
   filter or column mask on that table selects every column, so every such reader fails, whichever
   column the policy names. The message now says so ("The data files of `TABLE` do not all have
   the column `COLUMN` ...") and no longer lists the columns of one of the files, as the database
   does. It failed before too, never showing rows without the filter. A reader whose own SQL
   names the new column (`SELECT tier FROM ...`, or a subquery or view that leaves it out) gets
   the database's own line, without its list of candidates, and a hint that names the table and
   says its older files lack the column, the same whatever order the files are in.
2. **`lakana check rows`**: a check whose `SELECT` names a withheld column in another letter case
   or through a table alias (`o.note`) gets the sentence about the withheld column, as it did for
   the exact spelling; and a read that fails because maintenance removed the snapshot while the
   query was already reading it says the snapshot is gone. The query is asked again after a
   failure, and only an answer that the snapshot is gone changes the message.
3. A script that matched the database's text (`Referenced column ... not found`,
   `schema mismatch in glob`) on such a failure sees the new text instead.

See [Check your data](../how-to/check-your-data.md#look-at-the-rows-that-failed).

### The image runs Python 3.14

The Lakana image (`ghcr.io/lakana-labs/lakana`, used by the Compose bundle) moved from Python 3.13
to Python 3.14. A worker deploys a project with Python assets only when the project's
`requires-python` admits the worker's Python, so a project locked for 3.13 alone
(`requires-python = "==3.13.*"`, or `<3.14`) is refused with `uv.lock: requires-python '…' does
not admit the worker's Python 3.14.…`. Widen `requires-python` (the template of
`lakana project init` writes `>=3.11`), run `uv lock`, commit, and deploy again. Local mode
(`lakana serve`) runs on your own Python and is not affected.

### Delegation needs the ADMIN role

From this release only a principal with the `ADMIN` role on the instance can hand out access,
change groups and issue or revoke tokens. The three permissions behind this (`MANAGE_GRANT`,
`MANAGE_GROUP`, `MANAGE_TOKEN`) no longer work as single-action grants.

1. **Before you upgrade, make sure an administrator can sign in.** Run these commands as an
   administrator (the bundle's first administrator is `admin`, with the credential in the `team`
   profile). `lakana whoami` prints who your credential is. The JSON of `grant list` has one
   entry per grant: an administrator is a grant with `"role": "ADMIN"` and `"kind": "INSTANCE"`,
   for the principal in `principal_id` or, for a group, in `group_id`. The table of `grant list`
   names each subject (`user alice`, `group analysts`) where the caller may list principals and
   groups, and shows `principal <id>` or `group <id>` otherwise. To read the ids, list the
   principals and groups, then ask for the grants of each:

<!-- source: docs/examples/getting-started/run.sh#delegation-check -->
```bash
lakana whoami
lakana principal list
lakana --output json grant list
lakana group list
```

<!-- not tested: needs the name of a principal and a group of your instance -->
```bash
lakana grant list --principal NAME
lakana grant list --group GROUP
lakana group members GROUP
lakana token list NAME
```

   The members of a group with the `ADMIN` role are administrators too. The last command shows a
   principal's tokens: the key, the name and when it was last used. It does not show
   whether a token has expired or was revoked, and lists revoked ones too. The sure test is to use
   the token: the administrator signs in with it (`lakana login`) and runs `lakana whoami` and
   `lakana grant list`. If both print their table, the token works; if the server rejects the
   credential, it does not. Do this for at least one administrator before you upgrade.
2. **What stops working.** A principal or group that holds `MANAGE_GRANT`, `MANAGE_GROUP` or
   `MANAGE_TOKEN` as a single action can no longer grant access, manage groups or issue tokens,
   and a new grant of one of them on its own is refused. A grant of one of them that exists
   already is kept and does nothing. The server names up to twenty of them in a warning in its
   log when it starts (the line begins `N grant(s) of MANAGE_GRANT, MANAGE_GROUP or
   MANAGE_TOKEN as a single action have no effect`), and `lakana grant list` shows `no effect`
   in a `note` column for each, with a line under the table that says what it means and, for the
   first five, a note (the action and who holds the grant) followed by the command that revokes
   it with its whole id, alone on its own line so that you can copy it as it is (`--output json`
   has every grant and the full note, `no effect: <ACTION> needs the ADMIN role`). With
   `LAKANA_LOG__LEVEL=ERROR` the warning is not printed; the listing marks the grants in every case.
3. **What to do with them.** Give the `ADMIN` role to whoever should keep the ability, or let an
   administrator do those tasks, and revoke the dead grants. `ID` is the grant's id, from the
   lines under the table of `grant list` or from its JSON; for a group, use `--group` instead of
   `--principal`:

<!-- not tested: needs the name of a principal and the id of a grant of your instance -->
```bash
lakana grant create --kind INSTANCE --principal NAME --role ADMIN
lakana grant revoke ID
```

4. **The rule is not retroactive.** What a holder of one of the three created before the upgrade
   stays: grants, group memberships and tokens. To review them, read the audit log, one command
   per event type (the option takes one value). In the JSON, `principal_id` is the principal that
   acted and `detail` names the target (who was given the grant, which group and member, which
   token's owner):

<!-- source: docs/examples/getting-started/run.sh#delegation-audit -->
```bash
lakana --output json audit list --event-type GRANT_CREATED --all
lakana --output json audit list --event-type GROUP_MEMBER_ADDED --all
lakana --output json audit list --event-type PAT_ISSUED --all
```

   To look at one holder only, add `--principal-id ID` with the `principal_id` that the JSON of
   `grant list` shows for that holder's grant.
5. **If no administrator can sign in any more**, there is a way back that needs access to the
   database. It is what the current code requires and nothing more. At every start the server
   restores its first administrator (the principal named by `LAKANA_BOOTSTRAP_ADMIN`, `admin`
   unless you set it for the server; the Compose bundle does not) when no active principal holds
   the `ADMIN` role at `INSTANCE` scope, and no API call can leave an instance without one. So
   the way back revokes that role from **every** principal and then restarts the server.

   **The consequence:** after it, only the restored administrator holds the `ADMIN` role, and it
   has to give the role to the others again. Take a backup first (see
   [Backups](../how-to/deploy-with-compose.md#backups)). With the Compose bundle, in the folder of
   the bundle, first write down who holds the role now:

<!-- not tested: reads the database of a real instance -->
```bash
docker compose exec postgres psql -U lakana lakana -c \
  "SELECT id, principal_id, group_id FROM grants WHERE role = 'ADMIN' AND kind = 'INSTANCE' AND revoked_at IS NULL"
```

   Then revoke them and restart the server. **Run the statement once.** Run again after the
   restart it would revoke the restored administrator's role too:

<!-- not tested: changes a real database, and needs an instance whose administrators are locked out -->
```bash
docker compose exec postgres psql -U lakana lakana -c \
  "UPDATE grants SET revoked_at = now() WHERE role = 'ADMIN' AND kind = 'INSTANCE' AND revoked_at IS NULL"
docker compose restart server
docker compose logs server
```

   The server creates the restored principal, or reactivates it, gives it the `ADMIN` role,
   revokes its earlier tokens and issues one new token. **It never prints the token.** What
   happens depends on where the token comes from (the name is the one you configured):

   - The Compose bundle, and any server started with `LAKANA_BOOTSTRAP_PAT_KEY_ID`: the key id in
     `.env` was used by the token of the first start, and a revoked token keeps its key id, so the
     server **stops with an error** that names `LAKANA_BOOTSTRAP_PAT_KEY_ID` and no administrator
     is restored. Give it a pair never used before: in `.env`, replace
     `LAKANA_BOOTSTRAP_PAT_KEY_ID` with 16 new hex digits and `LAKANA_BOOTSTRAP_PAT_SECRET` with a
     new random string (for example the output of `openssl rand -hex 8` and of `openssl rand -hex 32`),
     then `docker compose up -d server`. The token that works is
     `lakana_pat_<LAKANA_BOOTSTRAP_PAT_KEY_ID>_<LAKANA_BOOTSTRAP_PAT_SECRET>`, made of the new
     values; the server logs only a DEBUG line (set `LAKANA_LOG__LEVEL` to `DEBUG` to see it).
     Sign in with it.
   - A server started with `LAKANA_BOOTSTRAP_TOKEN_FILE` and no key id: its log has a WARNING line
     that names the administrator, the key id and the file, and the token is in that file
     (mode 0600; read it as the server's user). **Delete the file** once you have signed in; the
     server refuses to start while a file is in the way.

   Sign in with the token, as in
   [Revoking the bootstrap credential](../how-to/deploy-with-compose.md#revoking-the-bootstrap-credential),
   and give the `ADMIN` role back to the others.

   A second restart does **not** issue another token, because an administrator exists again. If
   you lost the token, run the `UPDATE` once more and restart the server: it restores the
   principal again, with another new token (a new key id pair, or a new file, as above).
   Deactivating the principals instead of revoking their grants is not described here.

### Package sources are checked

Before this release no package source in a project's `uv.lock` was checked. Now a lock may name
only these sources: the public index (PyPI), the folder `wheelhouse` of the project, the
operator's extra index (`LAKANA_RUN__INDEX_URL`) and the package indexes an administrator
registered. See [Use a private package index](../how-to/private-package-index.md).

1. **A deployed project whose lock names any other index stops at its next execution**, and a new
   deploy of it is refused. A dependency from git, from a single file URL or from another local
   folder is refused the same way. The task fails with a message that begins `uv.lock: takes …
   from the package index …, which is not registered on this instance` and, for a project deployed
   before the upgrade, contains the sentence `The package indexes registered on this instance no
   longer match this project version`.
2. **What to do.** Two steps, both described on the page
   [Use a private package index](../how-to/private-package-index.md). First an administrator
   registers the index with `lakana index add` (the credential is optional). Registering alone
   is enough only for a project whose `pyproject.toml` already declares the index as a
   `[[tool.uv.index]]` table with `explicit = true`: its next run goes on. A project that
   declares the index as a plain `[[tool.uv.index]]` table, with `default = true`, or through
   `index-url` or `extra-index-url` then fails with a message that begins `pyproject.toml: the
   index …` and goes on `is a registered package index and needs`, or, for the two settings,
   one that names the setting and goes on `names the registered package index`. Such a project
   declares the index as a
   `[[tool.uv.index]]` table with `explicit = true`, names the packages that come from it under
   `[tool.uv.sources]`, and is locked (`uv lock`) and deployed again. An index that serves
   **every** package, such as a mirror of PyPI, does not belong in the registry: the operator
   sets it as `LAKANA_RUN__INDEX_URL` for the worker, and a lock may then name it without
   `explicit`. A git or URL dependency has to move to an index: publish it there, register the
   index and run `uv lock` again.
3. **The worker builds with `uv sync --frozen --no-config`.** It reads the lock and the index
   definitions in `[[tool.uv.index]]`, and ignores a project's `[tool.uv]` settings and any
   `uv.toml`, a system-level one on the worker's host included. For example these stop applying
   on the worker: `no-build`, `no-binary-package`, `required-version`, `compile-bytecode`, and
   proxy and TLS settings (the operator's `LAKANA_RUN__HTTPS_PROXY` and `LAKANA_RUN__CA_BUNDLE`
   still apply). They still shape the lock when you run `uv lock` on your machine. A `uv.toml` at
   the root of a project is refused at deploy, as before.
4. **A project that uses only PyPI and `wheelhouse` needs nothing,** unless it relied on one of
   the settings of item 3 on the worker: then that setting no longer applies there.

### Queries run in a process of their own

The worker no longer runs a query inside its own process. It starts a process for each query, and
it can end that process. That gives the time limit, a cancel and the memory limit something to act
on. How to use it: [Stop a query](../how-to/stop-a-query.md).

1. **Run the migrations; `0021` adds one column to `query_runs`.** The column keeps a default, so
   an old server or worker that still writes a query run while you upgrade goes on working: you do
   not have to stop them first. Going back: `0021`'s downgrade turns every `CANCELLED` run into a
   `FAILED` one with the cause `cancelled`.
2. **A query run has a fifth status, `CANCELLED`, which is final.** A program that waits for a
   query must treat it as an end. The SDK and the CLI of this release do; an older `lakana`
   package keeps polling a cancelled query until its own timeout, so upgrade the clients with the
   server.
3. **Each query costs about a tenth of a second more than before** (80 ms measured for
   `SELECT 42`): the worker starts a process for it.
4. **The time limit is hard.** A query that used to run on after
   `LAKANA_QUERY_LIMITS__TIMEOUT_SECONDS` now ends, at the latest
   `LAKANA_QUERY_LIMITS__KILL_GRACE_SECONDS` (10, a new setting) later, with the cause `timeout`.
5. **A worker over its memory limit ends its largest consumer first** on Linux, a running query
   or a running Python task, whichever uses more memory. A query fails with the cause
   `out_of_memory` (with a new message); a task's attempt fails as transient with a new message
   and is retried within its attempts. The worker stops itself only if that was not enough or
   nothing could be ended (a task still building its environment cannot). Nothing to set. On
   macOS the worker stops as before.
6. **A worker that shuts down gives a running ad-hoc query**
   `LAKANA_RUN__DRAIN_GRACE_SECONDS` (20) and then ends it; before, it waited for the query however
   long it took. The Compose bundle's `stop_grace_period` of 45 s covers both graces.
7. **At start-up the worker starts one query process as a check.** A worker whose environment
   cannot start it stops with a message that names the cause.
8. **Limits that stay.** DuckDB's own memory setting is still a target, not a bound. On macOS and Windows the process
   handling has the limits it has for Python tasks. On macOS Lakana needs Python 3.13 or
   newer: with an older one `lakana server start --local` stops before it starts anything, and a
   worker started by hand stops at start, each with a message that says so. A query may read about 120,000 data files: the
   request the query process gets is limited to 64 MiB, and a query over it is refused before it
   starts, with a message that says to write the table again with `replace` so that its data lands in
   fewer, larger files.
9. **Ctrl-C in `lakana sql` and `lakana query wait` now cancels the query.** Before, the query ran
   on. For `lakana sql --into`, a Ctrl-C now stops the write: the table keeps the snapshot it
   had.
10. **Two audit entries are new.** A cancel request that the server accepts is audited as
    `QUERY_CANCELLED`. A cancel that is refused (the query is somebody else's, or does not exist)
    is recorded as `AUTHORIZATION_DENIED` with the reason `not_submitter`.

### Queries and deploys cannot get stuck

Before this release a query or a deploy whose worker was killed stayed `RUNNING` for ever, and a
cancel of it did nothing. Now every worker registers and writes a heartbeat to the database, and
the platform ends what a lost worker held. How it looks to a user:
[A worker that is lost](../how-to/stop-a-query.md#a-worker-that-is-lost). Why a query waits:
[Why is my query or task waiting?](../how-to/why-is-it-waiting.md).

1. **Run the migrations; `0022` adds the table `workers`, a column `worker_id` on `query_runs` and
   on `deploy_runs`, and two indexes on `query_runs`.** Nothing is converted. Going back: the
   downgrade drops them, and a run that was ended with the cause `worker_lost` keeps it, which an
   earlier release shows as a cause it does not know.
2. **Stop every worker of the old release before you migrate, and start the new ones after it.** A
   worker of the earlier release does not register and records no worker id on its runs, so the
   new scheduler ends its queries and its deploys once they started `LAKANA_RUN__LEASE_SECONDS`
   (60 s) ago. Mixed versions are not supported; this is the rule "Upgrade the server and every
   worker together" of [What every upgrade asks](#what-every-upgrade-asks). The steps for a
   Compose instance are in [Upgrading](../how-to/deploy-with-compose.md#upgrading).
3. **A query or a deploy that is `RUNNING` when you upgrade has no worker recorded.** The scheduler
   ends it once it started a lease ago. Every run that an earlier release left `RUNNING` for ever
   is therefore ended within about a minute after the new workers are up: a query shows `FAILED`
   with the cause `worker_lost`, a deploy shows `failed` and activated nothing. Nothing is run
   again by itself: run the query or deploy again.
4. **From now on a lost worker's work ends after about a minute.** A worker counts as lost when its
   last heartbeat is `LAKANA_RUN__LEASE_SECONDS` (60 s) old; it writes one every
   `LAKANA_RUN__RENEW_SECONDS` (20 s). The scheduler looks every
   `LAKANA_RUN__SCHEDULER_INTERVAL_SECONDS` (1 s) and ends what the lost worker held, with the
   cause `worker_lost` and a message that says to run it again. A scheduler that just took over, or
   was away for more than half a lease, first waits `LAKANA_RUN__RENEW_SECONDS` plus 5 s so that
   the workers can beat. A cancel of a query whose worker is gone is answered at once. A write
   that had already been committed ends `SUCCEEDED`, so that running it again does not write it
   twice; it shows fewer details than a write the worker finished itself (no watermark, no schema
   difference, no lineage summary). The write of a pipeline's SQL task is treated the same way,
   and the task with it: when the worker is lost after the write was committed, the task ends
   `succeeded` and is not run again, whichever attempt it is on and also while the run is being
   cancelled (a task whose table has [checks](../how-to/check-your-data.md) is the exception, see
   [Data quality checks](#data-quality-checks)). Its message says that the worker was lost afterwards; it has no watermark or
   schema change either, and its duration runs until the platform found the commit.
5. **Three settings have to fit together.** `LAKANA_RUN__LEASE_SECONDS` must have the same value
   for the server and for every worker. `LAKANA_RUN__RENEW_SECONDS` must be below it; a worker
   writes a warning to its log at start when it is more than half of it, because one late heartbeat
   would then make the worker count as lost. `LAKANA_RUN__SCHEDULER_INTERVAL_SECONDS` is the
   interval above. There is no new setting.
6. **The REST API and the SDK have four additions.** A queued query's status, and a task of a run
   that waits, carry `waiting_for` (a `code` and a `message`; `null` when nothing is waited for),
   and a failed run can have the cause `worker_lost`. Two list endpoints are new,
   `GET /api/v1/environments/{env}/queries` and `GET /api/v1/workers`, with the SDK methods
   `client.queries.list` and `client.workers.list`. An older `lakana` package ignores
   `waiting_for` and does not know the cause: it shows the message like for any cause it does not
   know.
7. **New commands.** `lakana query list` lists the queued and running queries of an environment
   (`--all` adds those that ended in the last 24 hours), and `lakana worker list` the workers and
   whether each is alive (it needs `MANAGE_ENVIRONMENT` on the instance). `lakana sql` and
   `lakana query wait` print `Waiting: <reason>` on standard error when a query has been queued
   for 3 seconds; they print nothing about it with `--output json`. See
   [Stop a query](../how-to/stop-a-query.md#find-a-query) and
   [Why is my query or task waiting?](../how-to/why-is-it-waiting.md).
8. **Limits that stay.** On a local instance, after the
   machine slept, a running query is ended if its worker sends no heartbeat within about half a
   minute after waking: run it again. For up to a minute after a worker died, `lakana worker list`
   and the reasons for waiting still count it as alive. The minute holds when another worker can
   take over the scheduler's role. Every database connection asks PostgreSQL to probe its client
   and to drop the connection after about two thirds of `LAKANA_RUN__LEASE_SECONDS` once its machine
   no longer answers, which is expected to free the role of a worker that lost power or its
   network. Before this release nothing
   asked, and PostgreSQL could keep such a connection for hours. A PostgreSQL that refuses these
   settings is logged once at the start of the worker or server and Lakana keeps running; then the
   old limit applies. `lakana scheduler status` shows which worker holds the role and when it last reported; if that worker is gone and the role stays with it for much longer than a minute, ending its database session in PostgreSQL (`pg_terminate_backend`), or restarting PostgreSQL, frees it; restarting the other workers does not.

### Workers for one kind of work, and a limit per user

A worker can now take only ad-hoc queries, or only pipeline work, and one user can run only so
many ad-hoc queries at once. How to use it:
[Separate workers for ad-hoc queries and pipelines](../how-to/deploy-with-compose.md#separate-workers-for-ad-hoc-queries-and-pipelines)
and [Why is my query or task waiting?](../how-to/why-is-it-waiting.md#a-queued-query).

1. **Run the migrations; `0023` adds the column `takes` to the table of workers.** Nothing is
   converted: an existing worker reads `all`, and takes every kind of work, as before.
2. **With one or two workers nothing changes.** That includes the Compose bundle's default of
   two. With **three or more workers that take ad-hoc queries**, one user or service account runs
   at most all but one of them at once by default: with three workers that take ad-hoc queries, one
   user can have two queries running at once; with four, three. A further query of
   that user waits and says `user_limit` while a worker is free; it starts when one of theirs
   ends. A script or a BI tool that runs queries in parallel under one account is such a user.
   To get the earlier behaviour back, set `LAKANA_QUERY_LIMITS__RUNNING_PER_PRINCIPAL` to the
   number of workers, or to any number of 1 or more of your own. Set the same value on the server
   and on every worker.
3. **Two new settings.** `LAKANA_WORKER__TAKES` is `all` (the default), `interactive` or
   `pipeline`. `LAKANA_QUERY_LIMITS__RUNNING_PER_PRINCIPAL` is `auto` (the default) or a whole
   number of 1 or more.
4. **The Compose bundle has two optional services**, `worker-interactive` and `worker-pipeline`,
   started by `LAKANA_WORKERS_INTERACTIVE` and `LAKANA_WORKERS_PIPELINE` in `.env` (both `0` by
   default). A bundle generated by an earlier release does not have them: generate a new one with
   `lakana bundle init` into an empty folder and copy the two services, or edit yours. The steps
   are in [Upgrading](../how-to/deploy-with-compose.md#upgrading). The bundle now needs Docker
   Compose 2.24 or later (it was 2.23): a service with no replica makes `docker compose up --wait`
   fail on 2.23.
5. **Upgrade the server and every worker together,** as
   [What every upgrade asks](#what-every-upgrade-asks) says. A worker of the earlier release
   does not register (see the note above): `lakana worker list` does not show it and the
   automatic limit does not count it. Stop every old worker before you migrate.
6. **The REST API, the SDK and the CLI gain** the field `takes` on a worker (`GET
   /api/v1/workers`, `client.workers.list`, `lakana worker list`) and two wait reasons,
   `no_worker_of_kind` (with `other_workers`) and `user_limit` (with `running` and `limit`). An
   older `lakana` package does not know the two codes and shows their sentence.
7. **Limits that stay.**
   - A queued deploy shows no reason why it waits, also when no worker takes pipeline work
     ([issue 92](https://github.com/lakana-labs/lakana/issues/92)); a later release added it.
     Look at the `takes` column of `lakana worker list`.
   - The limit per user is exact on PostgreSQL's default isolation level, which Lakana does not
     change.
   - Each worker applies its own value of the limit. Give the server and every worker the same
     one.
   - A worker still runs one query at a time. Several queries per worker are not part of this
     release ([issue 81](https://github.com/lakana-labs/lakana/issues/81)).

### Data quality checks

A project can now keep checks under `checks/`: [Check your data](../how-to/check-your-data.md).
What it asks of you:

1. **Run the migrations; `0024`, `0025` and `0026` are the three.** `lakana-server migrate` applies them as
   always, the Compose bundle's `migrate` service first, and a local instance when it starts.
   Every new column is empty or has a default, so an existing run, task or table reads as "no
   checks", and a table reads as one that keeps no data after a failed check (`0025`, see
   [Keep the data of a failed check](../how-to/check-your-data.md#block-keep-or-warn)). `0026` adds
   an empty column to the query runs; a query that was run before reads as showing no check's rows.
2. **A project without a `checks/` directory runs unchanged.** `lakana init` now writes one example
   check next to its example asset. If you delete the example asset, delete the check too, or the
   deploy is refused (see [Checks](../reference/checks.md#what-a-deploy-refuses)).
3. **A project with checks needs workers of this release.** Its project version has the manifest
   version 4. A worker of the earlier release refuses it with its message that says to update the
   worker, so upgrade the workers with the server, as every upgrade asks. A worker of the earlier
   release does not know `lakana check rows` either and would answer such a query from the table
   as it is now, so upgrade every worker before anyone uses the command.
   **The server too, before the first deploy of a project that has a `checks/` directory.** A run
   that a server of the earlier release starts for such a project cannot be checked: that server
   does not know checks. A worker of this release does not build such a table. Its task fails
   before anything is written, with "This run was started by a server that does not know checks,
   but the project has checks for `silver.orders`. Upgrade the server to the version of the
   workers, then run again." Upgrade the server, then run again.
4. **A task whose table has checks does not count as done when its worker is lost after the
   write.** Without checks, a write that was committed still ends the task `succeeded`
   ([Stop a query](../how-to/stop-a-query.md#a-worker-that-is-lost)). With checks, the task is
   taken again and runs only its checks, so a table that was written and not checked does not let
   the tables below it start.
5. **A commit that would leave a table with no current snapshot is refused,** also through the
   Iceberg REST catalog, because readers would see an empty table. So is a commit that publishes
   a table that a failed first build left not published by pointing at an existing snapshot. An
   engine that removed a table's `main` reference on purpose would now be refused; none is known.
   The message says to drop the table, or to write the rows it should hold.
6. **`lakana check rows` shows the rows a failed check found, for seven days.** A set-back keeps
   the failed state of the table under a tag named `lakana-check-failed-` and the run's
   identifier, and `lakana table maintain` removes the tag and its snapshot once the snapshot is
   more than seven days old, whatever `--keep-days` says. Look at the rows you need before then
   (see [Look at the rows that failed](../how-to/check-your-data.md#look-at-the-rows-that-failed));
   the number of rows stays in `lakana check list`. The report of `lakana table maintain` lists the
   removed tags as `tags_removed`.
7. **Nothing is converted.** A table is checked only by the checks you write for it.

### The log escapes control characters

Both processes now write control characters in a log record as text (an escape as `\x1b`, a
carriage return as `\x0d`; a tab becomes four spaces), so that a name, a path or a library's
message cannot forge a line or recolour a terminal. What changes for you:

1. **Every line after the first of a multi-line record, such as a traceback, starts with four
   spaces and `| `.** A search or an alert rule that matched a traceback line by its start (for
   example `^Traceback`) needs to allow the prefix. A line that does not start with a space is
   the start of a record.
2. **Uvicorn's level names have no colour on a terminal any more.**
3. **A record longer than 1 MiB of text is cut**, with a count of what was left out.

The details are in the paragraph "Control characters in the log" of
[Deploy with Docker Compose](../how-to/deploy-with-compose.md).
