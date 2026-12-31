# Drop and restore a table

After this guide you can drop a table, see which dropped tables can still be restored, bring one
back with its data and its access rules, delete a table's files for good, and do the same for a
whole environment. You need a managed
table (see [Getting started](../tutorials/getting-started.md)) and the right to drop tables, which
the data engineer and admin roles include.

Dropping a table removes it from the catalog at once: nobody can read it or write to it, and its
grants, row filters and column masks stop applying. Its files stay in storage for the **undo
period**, seven days by default, and during that time the table can be restored as it was. After
the undo period the worker deletes the files.

## Drop a table

Name the table as `namespace.table`. Without `--yes` the command asks first:

<!-- source: docs/examples/drop-and-restore-a-table/run.sh#drop -->
```bash
lakana table delete silver.orders --yes
```

The table is gone from `lakana table list` and from every query. The answer of the command says how
to restore it.

From the web interface, a drop asks for a recent passkey touch: one from the last 15 minutes, with
or without purging the files. The browser asks you to touch your passkey when yours is older. The
command line uses a token and is never asked. Restoring a table asks for no touch.
Someone who signs in through the organisation's identity provider confirms there instead, then
presses the action again
([single sign-on](bring-your-team-onto-single-sign-on.md#what-linking-changes-for-a-person)).

In the web interface, open the table's page and choose **Actions**, then **Drop…**. The menu shows
**Drop…** only if you may drop the table. The dialog says what a drop does: the table leaves the
catalog with its grants, row filters and column masks, and you can restore it from **Dropped**
during the undo period (7 days unless your operator changed it). Check **Delete the files now: the
table cannot be restored** to purge the files as `--purge` does (see
[Delete a table's files now](#delete-a-tables-files-now)). Press **Drop the table**; the Catalog
opens at the **Dropped** view of the table's namespace and says "Dropped gold.sales.orders." In a
protected environment the dialog also asks why you break the protection of the environment, the
same reason `--break-glass` takes.

If a row filter or column mask on the table applies to you, only an administrator may drop it,
rebuild it or delete its environment, because each takes the policy away
([the rule](../reference/access.md#what-only-an-administrator-may-do-whatever-else-you-hold)).

If the drop is refused, or the passkey touch fails, the dialog stays open with the server's
sentence and nothing is dropped; **Cancel** closes it.

## When a project builds the table

A table or view that a deployed project builds is defined in git, so it is changed in git.
`lakana table delete` refuses it with a 409 and names the file that defines it:

<!-- output -->
```text
`silver.clean` is built by a deployed project. Defined in analytics/assets/silver/clean.sql. Remove it there and deploy; then drop it from Orphans. To build it again from git instead: `lakana table rebuild silver.clean --env dev --reason "…"`.
```

In the web interface, **Drop…** under the table's **Actions** is shown but cannot be chosen, and the
menu says `Drop is off: analytics/assets/silver/clean.sql defines this. Remove it there and deploy,
then drop it from Orphans.` with the repository and the file that define the table; a screen reader
hears it when the menu opens. **Rebuild from git…** stays available. If a deploy makes the table
git-owned after you opened its page, the Drop dialog shows the server's sentence above and stays
open.

Neither `--purge` nor a break-glass reason gets past this, and the REST API, the UI and Iceberg
clients refuse alike. To build it again from git instead, see
[Rebuild a table from git](#rebuild-a-table-from-git). To drop such a table:

1. Remove its asset from the project in git and deploy. The table stays, now built by nothing.
2. Find it among the orphans and drop it. In the web interface, open **Catalog**, choose **Orphans**
   and the environment, and press **Drop** beside it. Its row then says it can still be restored,
   and **Restore it from Dropped** opens the Dropped view of its namespace. On the command line:

<!-- source: docs/examples/drop-and-restore-a-table/run.sh#drop-orphan -->
```bash
lakana orphans --env dev
lakana table delete silver.clean --env dev --yes
```

<!-- output: drop-and-restore-a-table#drop-orphan -->
```text
┏━━━━━━━━━━━━┳━━━━━━━━━━━━━━┳━━━━━━━┳━━━━━━━━┓
┃ repository ┃ table        ┃ kind  ┃ state  ┃
┡━━━━━━━━━━━━╇━━━━━━━━━━━━━━╇━━━━━━━╇━━━━━━━━┩
│ analytics  │ silver.clean │ TABLE │ exists │
└────────────┴──────────────┴───────┴────────┘
Deleted table dev/silver.clean. Restore it during the undo period with `lakana table undrop silver.clean --env dev`; `lakana table list silver --env dev --dropped` shows until when.
```

Only the project's own runs create what it declares. These refuse a declared name with a 409,
whatever the project declares there (a table, a view or an artifact):

- `lakana table create` and `lakana table create-external`;
- a `lakana load` or `PUT …/data` that would create the table;
- a `lakana sql … --into NAME --mode view` of yours that would create the view;
- a `lakana artifact upload` that would create a new artifact;
- `lakana table undrop OLD --as NAME`;
- an Iceberg client's create, or its rename onto the name.

A `--mode view` query of yours cannot replace the SQL of a view the project builds either:
change the view in git and deploy. Choose another name, or remove the asset and deploy first.

An Iceberg client cannot rename a table the project builds either. The answer is
``` `silver.clean` is built by a deployed project. Defined in analytics/assets/silver/clean.sql. Rename it there and deploy.```
(or, to someone who may not read the table,
`A deployed project defines this table; rename it in git and deploy.`).

Some tables carry a declared name and can still be dropped: an external table, and a table under
the name of an asset that produces an artifact. The refusal applies only when the project builds
the same kind of object that is there.

Someone who may not read the table is not told the repository or the file. They see
`A deployed project defines this table; change it in git.`

## Rebuild a table from git

Rebuild when the table a project builds holds wrong data and you want it built again from its
definition: its history columns were lost in a manual replace, a source was corrected, or a
`replace` asset needs a clean start. Drop is for a table nobody builds; `lakana table rebuild` is
for one a deployed project does.

<!-- source: docs/examples/drop-and-restore-a-table/run.sh#rebuild -->
```bash
lakana table rebuild silver.clean --env dev --reason "history columns lost after a manual replace" --yes
```

It does two things in one step:

1. **Drops the table.** The drop keeps its undo period like any other: restore the old table within
   it with `lakana table undrop silver.clean --as clean_before`.
2. **Queues a run** of the asset that defines the table, from the deployed version of its project.
   The run creates the table again.

After a deploy that switches an existing table to `write: history`, its run refuses the table,
which lacks the history columns. Run `lakana table rebuild NAME --reason "…"` then: the deploy has
already made the new version current, so the rebuild builds the table as a history table.

The command asks first; `--yes` (used above) skips the question. It then names the run and the file that builds
the table:

<!-- output: drop-and-restore-a-table#rebuild -->
```text
Dropped dev/silver.clean and queued run 9f1c2d3e-5a47-4b8e-9c0d-7e61a2b34f10 of analytics, which builds it again from assets/silver/clean.sql. Follow it with `lakana runs show 9f1c2d3e-5a47-4b8e-9c0d-7e61a2b34f10 --env dev`.
```

Follow the run with the command it names. If you may not read the table, the file is left out of
the line: the run and its repository are shown anyway.

What it needs:

- the right to drop the table **and** the right to run in the environment. Both are checked before
  anything happens;
- `--reason`, 10-500 characters on one line. It is recorded in the audit log;
- from the web interface, a recent passkey touch, as for a drop. The command line uses a token and
  is never asked.

In a protected environment the run writes as the deployment's run principal. Rebuilding from
outside a run needs `--break-glass`, which sends the same `--reason` as the break-glass reason and
needs `MANAGE_ENVIRONMENT`.

In the web interface, open the table's page and choose **Actions**, then **Rebuild from git…**. The
menu shows it only if you may rebuild the table. The dialog says what happens: it drops the table,
which you can restore like any drop, and queues a run of the asset that builds it. Type why it is
rebuilt in **Why it is rebuilt (recorded in the audit log)**; **Rebuild** stays unavailable until
you do. In a protected environment the dialog says that your reason is also sent as the reason you
break the protection, as `--break-glass` does; the server checks its length and its sentence
shows if the reason is too short. After the rebuild the dialog names the run, the repository and
the file, as the command does, such as "Dropped gold.sales.orders and queued run 9f1c… of
analytics, which builds it again from assets/silver/orders.sql.", with **Copy command** for
`lakana runs show RUN_ID --env ENV`. **Close** opens the Catalog at the table's namespace: the
table is gone until its run builds it again. A refusal, or a failed passkey touch, stays in the
dialog with its sentence, and nothing was dropped.

When it is refused, nothing was dropped:

- **No project builds the table.** Drop it with `lakana table delete` instead (see above).
- **It is an artifact.** Rebuild works on tables and views. Free space with
  `lakana artifact version delete NAME VERSION`.
- **Another run of the project is active.** The message names it. Wait until it ends, then rebuild
  again.

## See what can be restored

`--dropped` lists the tables dropped from a namespace whose files are not deleted yet, newest first:

<!-- source: docs/examples/drop-and-restore-a-table/run.sh#list -->
```bash
lakana table list silver --dropped
```

`purge_after` is the moment the undo period ends (UTC). `restorable` is `yes` until then, and `no`
once it has passed or the worker has started to delete the files. You see the dropped tables of a
namespace if you may read the tables in it.

To see the tables dropped from every namespace of the environment, leave out the namespace:
`lakana table list --dropped`. It lists one page, newest drop first, with each table's namespace;
`--limit` and `--cursor` page on, and the last line names the command for the next page. The route is
`GET /api/v1/environments/{env}/dropped-tables`, and the SDK's `client.tables.iter_dropped(env)`
walks every page.

In the web interface, open **Catalog** and choose **Dropped** above the list. It lists the tables
dropped from one environment, newest first, with the namespace each was dropped from, when it was
dropped ("2 days ago") and until when it can be restored ("in 5 days"); hover either for the exact time. Choose an environment in the tree first: with none
chosen, the page lists your environments to pick from. Choose a namespace in the tree to see only
the tables dropped from that namespace. **Show more** adds the next page. A table whose undo
period has ended says "No longer restorable" and has no button. The view says so when nothing that can
still be restored was dropped there. If the server refuses the list, for example because you may
not read the environment, the page shows its sentence with **Try again**.

## Restore a table

<!-- source: docs/examples/drop-and-restore-a-table/run.sh#undrop -->
```bash
lakana table undrop silver.orders
```

The table comes back as it was when it was dropped:

- the same table, with the same id and the same data and history (an engine that kept the table's
  id sees the same table);
- its description and the descriptions of its columns, and its owner;
- the model its asset header declared when it was dropped (kind, grain, key, references and measures), as
  `lakana table show` shows it; the next deploy brings it up to date with the header;
- exactly the grants, row filters and column masks that the drop took away. One that was revoked
  before the drop stays revoked.

What does not come back is the record of who read the table: [table health](../reference/table-health.md)
counts readers again from the restore on.

A table can be restored under its own name when a deployed project declares that name as a
table or a view: that is the table the project builds. When the project declares its name as an
artifact, the restore is refused with the `is declared by a deployed project` message; restore it
under another name with `--as`, one that no deployed project declares.

Restoring needs the right to drop tables and the right to create tables in the namespace. In a
protected environment it is refused like any other change outside a run; add `--break-glass` with a
`--reason`, as for a create.

In the web interface, press **Undrop** on the row in the Dropped view of the Catalog. It restores
the table at once, removes the row and says "Restored gold.sales.orders" with a link to the table's
page; the focus moves to that line. A person may press it if the server lists `undrop` for the row,
which needs the same rights as the command. In a protected environment the button first opens a
dialog that asks why you break the protection of the environment, the same reason `--break-glass`
takes; the audit log records it, and the server's sentence shows if it refuses the reason.

### When the name is taken

If a new table has the dropped table's name, restore the old one under another name in the same
namespace:

<!-- source: docs/examples/drop-and-restore-a-table/run.sh#as -->
```bash
lakana table undrop silver.orders --as orders_before
```

In the web interface, **Undrop** on that row shows the server's sentence ("A table orders already
exists in silver ...") in a dialog with a field **Restore as**; type the other name and press
**Undrop** again.

If a name was dropped more than once, `lakana table undrop` brings back the newest. Restore it, or
drop the table that holds the name, then run the command again (with `--as` if needed) for the
older one.

## Delete a table's files now

`--purge` skips the undo period: the worker deletes the files at its next clean-up, and the table
cannot be restored.

<!-- source: docs/examples/drop-and-restore-a-table/run.sh#purge -->
```bash
lakana table delete silver.orders_before --purge --yes
```

## When the files are deleted

The worker's sweep deletes a dropped table's files **no earlier than the end of its undo period,
and no later than one sweep after it**. The sweep runs every `LAKANA_RUN__SWEEP_INTERVAL` seconds
(an hour by default); see [The sweep](deploy-with-compose.md#the-sweep). With the sweep turned off
(`LAKANA_RUN__SWEEP_INTERVAL=0`) nothing is deleted.

- **The length of the undo period** is `LAKANA_TABLES__UNDO_DAYS`, a setting of the server and the
  workers (7 by default, 0 to 365; see [Settings](../reference/settings.md)); set the same value for
  both. Each drop records the end of its own period, so a change applies to later drops only. With
  0, every drop is deleted at the next sweep and cannot be restored, except a table that expired
  because of its retention, which can always be restored for at least a day.
- **With versioning on the bucket**, a deleted file stays as an older version of its object, and the
  bucket's own rules decide when it is gone.
- **A table nested inside another table's directory** (in a namespace named after that directory)
  keeps its files for its own undo period even when the outer table is purged: the outer table's
  files wait until the nested one is restored or deleted.
- **An external table's files are never deleted.** Dropping one removes the catalog entry only; it
  is not listed by `--dropped` and cannot be restored. Register it again with
  `lakana table create-external`, or **New external table** in the Catalog (see
  [Register files as an external table](register-files-as-an-external-table.md)). A view has no
  files; a deploy of its project creates it again.
- **The table's name stays in the usage records** of the days it existed, for up to 13 months after its files are
  gone, as it stays in the audit log. Only administrators read them ([Usage
  records](../reference/usage.md#how-long-they-are-kept)).
- **Tables dropped before this release** have no undo period: their files stay, and the worker's log
  counts their directories as directories without a record. Remove them when you choose with
  `lakana env orphaned-locations`: see
  [Clean up files left by older releases](clean-up-files-left-by-older-releases.md).

## Delete and restore an environment

Deleting an environment drops every table in it the way `lakana table delete` drops one: the
tables' files stay for the undo period, and until it ends the whole environment can be restored.
You need the right to manage the environment, which the admin role includes.

<!-- source: docs/examples/drop-and-restore-a-table/run.sh#env-delete -->
```bash
lakana env delete sandbox --yes
```

From then on the environment is gone from `lakana env list`, from every query and from every engine
that reads it through the Iceberg REST catalog. Its views and external tables are removed (an
external table's files are never deleted); its artifacts stay with it. Its name stays taken until
the files are deleted, so an environment of the same name cannot be created meanwhile.

`--deleted` lists the deleted environments that can still be restored, and until when
(`purge_after`, UTC):

<!-- source: docs/examples/drop-and-restore-a-table/run.sh#env-list-deleted -->
```bash
lakana env list --deleted
```

Restore it before `purge_after`:

<!-- source: docs/examples/drop-and-restore-a-table/run.sh#env-restore -->
```bash
lakana env restore sandbox
```

Every table the deletion dropped comes back as `lakana table undrop` brings one back: the same
table with its data, and exactly the grants, row filters and column masks the deletion took away,
including the grants given on the environment itself. A table that was dropped before the
environment was deleted stays dropped; restore it afterwards with `lakana table undrop`. Views and
external tables do not come back. Deleting an environment revokes the grants given on it, so an
environment admin who deleted one cannot restore it: an administrator of the instance can.

`--purge` skips the undo period, for an environment you delete or one already deleted: the worker
deletes the files at its next clean-up, the environment cannot be restored, and its name is free
again after that clean-up.

<!-- source: docs/examples/drop-and-restore-a-table/run.sh#env-purge -->
```bash
lakana env delete sandbox --purge --yes
```

The environment itself is removed by the first sweep after its undo period that finds none of its
tables' files left. An environment deleted before this release kept every file and left no trace in
the catalog; nothing changes for it. To remove such leftovers, see
[Clean up files left by older releases](clean-up-files-left-by-older-releases.md).

### When the storage of a deleted environment cannot be reached

Older releases accepted a storage root in a scheme Lakana cannot read, such as `local://` or
`memory://`. The worker's clean-up cannot reach such a storage, so it skips the deleted environment
on every run, and the environment keeps its name: `lakana env create` refuses the name. An
administrator of the instance removes such an environment from the catalog with
`lakana env purge NAME --rows-only --yes`, for example `lakana env purge old --rows-only --yes`.

It removes the environment and its records of dropped tables, and the name is free again. Only the
root decides: a storage secret that cannot be used (missing, or bound to a connection, an index or a
repository) can be fixed, so such an environment is refused; fix the secret, and the clean-up
deletes it. A root that contains `::` is refused as well: releases before 0.18.0 wrote its files to the
part before `::`, and the environment is the only record of them. Look there, delete what you no
longer need yourself, and give a new environment another name. Its
files, if there are any, are not touched: delete them in the storage yourself if you no longer need
them. It is refused for an environment that is not deleted, and for one whose storage can still be
reached: the clean-up deletes that one's files and then the environment, and
`lakana env delete NAME --purge` has it do so at the next clean-up. It cannot be undone.

## Through the APIs

- **REST.** `DELETE /api/v1/environments/{env}/namespaces/{path}/tables/{name}` drops, with
  `?purge=true` to delete the files at the next sweep; from the web interface it asks for a passkey
  touch within the last 15 minutes (403 `step_up_required`), a token never does.
  `GET /api/v1/environments/{env}/namespaces/{path}/dropped-tables` lists the dropped tables (`name`,
  `namespace`, `uuid`, `kind`, `dropped_at`, `purge_after`, `restorable`).
  `POST /api/v1/environments/{env}/namespaces/{path}/tables/{name}/undrop` restores, with an optional
  body `{"new_name": "..."}`, and answers with the table.
  For an environment: `DELETE /api/v1/environments/{name}` (with `?purge=true`) answers 204
  without a body; with `?purge=true`, from the web interface it
  asks for a passkey touch within the last 15 minutes (403 `step_up_required`, nothing deleted), a
  token never does; `GET /api/v1/environments?deleted=true` lists
  the deleted ones with their `deleted_at` and `purge_after`; `POST /api/v1/environments/{name}/restore` restores one;
  `POST /api/v1/environments/{name}/purge-rows` removes a deleted environment whose storage cannot
  be reached from the catalog (204, no body); from the web interface it asks for a passkey touch
  within the last 15 minutes, a token never does.
- **SDK.** `client.tables.delete(env, "silver.orders", purge=False)`,
  `client.tables.list_dropped(env, namespace="silver")` and
  `client.tables.undrop(env, "silver.orders", new_name=None)`; for an environment
  `client.environments.delete(name, purge=False)`, `client.environments.list(deleted=True)` and
  `client.environments.restore(name)` and `client.environments.purge_rows(name)`.
- **Iceberg REST catalog.** A drop from an engine keeps the files for the undo period like any other;
  `purgeRequested=true` makes them due at the next sweep.

## If it does not work

| Message | Why | What to do |
|---|---|---|
| ``` `silver.orders` is built by a deployed project. Defined in analytics/assets/silver/orders.sql. ...``` | A deployed project builds the table; only git may remove it. | Remove the asset in git and deploy, then drop it from `lakana orphans --env dev`. See [When a project builds the table](#when-a-project-builds-the-table). |
| ``` `silver.orders` is declared by a deployed project. Defined in analytics/assets/silver/orders.sql. ...``` | You tried to create a table under a name a deployed project declares. | Choose another name, or remove the asset in git and deploy first. |
| `A deployed project defines this table; change it in git.` | As the two rows above, for someone who may not read the table. | Ask someone who may read it which project defines it. |
| `This needs a fresh passkey touch (within 15 minutes). Confirm with your passkey and try again.` | You dropped the table from the web interface, and your last passkey touch is older than 15 minutes. | Touch your passkey when the browser asks, then drop it again. Nothing was dropped. |
| `No dropped table 'orders' in silver can be restored: ...` | Nothing of that name was dropped there, or its files are already deleted. | Check the name with `lakana table list silver --dropped`. |
| `silver.orders cannot be restored as 'orders': a table of that name exists in silver now. ...` | A new table, view or artifact has the name. | Add `--as NEW_NAME`, or drop the new one first. |
| `silver.orders cannot be restored: its undo period ended at ... (UTC), ...` | The period is over, or the table was dropped with `--purge`. | The files are deleted or about to be; restore from a backup if you have one. |
| `silver.orders cannot be restored: the worker's sweep has started deleting its files, ...` | The sweep began deleting before the restore. | Restore from a backup if you have one. |
| `silver.orders cannot be restored: its files are gone ...` | Its metadata file was deleted from storage by something other than Lakana. | Restore from a backup of the storage if you have one. |
| `silver.orders cannot be restored: its namespace silver was dropped after it. ...` | The namespace is gone. | Create the namespace again (`lakana ns create`, or **New namespace** in the Catalog), then restore the table. |
| `No environment named 'sandbox'. It was deleted, and it can be restored with ...` | The environment was deleted. | Restore it with `lakana env restore sandbox` if you need it. |
| `Environment 'sandbox' cannot be created: an environment of that name was deleted, ...` | A deleted environment holds the name until its files are deleted. | Restore it, or delete its files now with `lakana env delete sandbox --purge`. |
| `Environment 'sandbox' cannot be restored: its undo period ended at ... (UTC), ...` | The period is over, or the environment was deleted with `--purge`. | The files are deleted or about to be; restore from a backup if you have one. |
| `Environment 'sandbox' cannot be restored: the worker's clean-up has started deleting ...` | The sweep began deleting one of its tables' files. | Restore from a backup if you have one. |
| `Environment 'old' was not purged: its storage can still be reached, ...` | `lakana env purge --rows-only` is only for an environment whose storage cannot be reached. | Let the clean-up delete it after its undo period, or run `lakana env delete old --purge`. |
| `Environment 'old' was not purged: its storage root ... contains '::', ...` | Releases before 0.18.0 wrote this environment's files to the part of its root before `::`. | Look there and delete what you no longer need yourself; choose another name for a new environment. |
| `Environment 'old' is not deleted, so its rows were not purged. ...` | Only a deleted environment can be purged. | Delete it first with `lakana env delete old`. |

## What the audit log records

- `TABLE_DROPPED` for every drop, by the person who dropped it: `reason` (`user`, or `purge` for a
  drop with `--purge`, `environment_deleted` for a table of a deleted environment, or `retention`
  with no person for a table that expired: see [Let tables expire](let-tables-expire.md)), `table_id`, `kind`, `purge_after` (empty for a table whose files are not
  deleted, such as an external table) and `revoked_policies`, the number of grants, row filters and
  column masks the drop took away.
- `TABLE_UNDROPPED` for a restore: `table_id`, `name`, `dropped_name`, `dropped_at`,
  `restored_policies`, the kind and id of each grant, row filter and column mask that came back,
  and `retention_cleared`, whether the restore removed an expiry day that had passed.
- `TABLE_PURGED` when the sweep deletes the files, with no person: see
  [The sweep](deploy-with-compose.md#the-sweep).
- `ENVIRONMENT_DELETED` for a deletion: `tables` (how many can be restored), `purge_after` and
  `purge`; each of its tables has its own `TABLE_DROPPED` with `reason` `environment_deleted`.
  `--purge` on a deleted environment records a second one with `already_deleted`.
- `ENVIRONMENT_RESTORED` for a restore: `tables`, `restored_policies` (how many came back) and
  `deleted_at`; each table has its own `TABLE_UNDROPPED` with `reason` `environment_restored`.
- `ENVIRONMENT_PURGED` when the sweep removes a deleted environment after its last files, with no
  person; or by the administrator who ran `lakana env purge --rows-only`, with `rows_only`,
  `locations`, the number of dropped tables' records that went with it, and `storage_root`, where
  any files it left are.
