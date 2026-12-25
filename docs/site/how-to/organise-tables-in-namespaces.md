# Organise tables in namespaces

After this guide you can create a namespace, see the namespaces of an environment, rename a namespace
or a table, and delete a namespace that is empty, on the command line or in the web interface, also
in a protected environment. You
need an environment (see [Getting started](../tutorials/getting-started.md)).

## Why namespaces

A namespace groups tables inside an environment, and its name is part of every table's name:
`gold.sales.orders` is the table `orders` in the namespace `gold.sales`. A namespace can sit below
another one, with a dot between them.

- **Layers.** A new environment has `bronze`, `silver` and `gold`, one for each layer of the
  medallion pattern: raw data, cleaned data, and the tables people read (see
  [Model a star schema](model-a-star-schema.md)). A table's namespace starts with one of them.
- **Teams and subjects.** Below a layer, a namespace per team or subject keeps their tables
  together, such as `gold.sales` and `gold.finance`. Access can be granted on a whole namespace,
  so a team can be given everything in its own.

A project's runs create the namespaces its assets write to. Create one by hand when you load,
register or write a table there yourself.

## Create a namespace

Creating a namespace needs `CREATE_NAMESPACE` on the environment or on the namespace above it:

<!-- source: docs/examples/organise-tables-in-namespaces/run.sh#create -->
```bash
lakana ns create gold.sales --env dev
```

The path is dotted, such as `gold.sales`. A namespace that exists already is refused with
`Namespace gold.sales already exists in 'dev'.` A new part of the path may not start or end with
a space: `" gold"` would look like `gold` in every list, so it is refused with
`Namespace component ' gold' starts with a space, so it would look like 'gold' in every list but
be a different name. Use 'gold' instead, or another name without a space at either end.` A new part
may hold only letters, decimal digits, `_`, `-` and the plain space, in Unicode NFC (see
[the upgrade note](../explanation/upgrades.md#notes-for-0230)). Properties, free-form `key=value` pairs, are set with `--property` on the
command line.

**In the web interface,** open **Catalog** and choose the environment, or the namespace to create
one beneath, in the tree. **Actions** above the tree shows what you may do there; choose **New
namespace…**. The **Path** field starts with the chosen namespace and a dot (`gold.`), or empty
under an environment: complete it and press **Create**. The Catalog opens the new namespace and
says "Created namespace gold.sales." once: a reload or Back does not show it again. A refusal
stays in the dialog, word for word, with the path as you typed it. The web interface creates a
namespace without properties.

Every dialog that changes something first asks the server whether the environment is protected.
**Create**, or any other confirm button, pressed before that answer is in shows "Checking whether
the environment is protected…" and acts once it knows; in a protected environment it asks for the
reason first instead. If the check fails or is refused, nothing is sent: press the button again.

If you may create namespaces but not read them, the tree shows a namespace only once it holds a
table you may read. The Catalog then stays where it was and says so: "Created namespace
gold.sales. You may not read the namespaces of dev, so the tree does not show it while it holds no
table you may read."

## See the namespaces

**In the web interface,** open **Catalog**. Its tree shows the environments and namespaces you may
read, with the number of tables you may read in each.

On the command line, list the namespaces of an environment:

<!-- source: docs/examples/organise-tables-in-namespaces/run.sh#list -->
```bash
lakana ns list --env dev
```

<!-- output: organise-tables-in-namespaces#list -->
```text
┏━━━━━━━━━━━━┳━━━━━━━━━━━━┓
┃ path       ┃ properties ┃
┡━━━━━━━━━━━━╇━━━━━━━━━━━━┩
│ bronze     │ {}         │
│ gold       │ {}         │
│ gold.sales │ {}         │
│ silver     │ {}         │
└────────────┴────────────┘
```

Only the namespaces directly below one:

<!-- source: docs/examples/organise-tables-in-namespaces/run.sh#list-parent -->
```bash
lakana ns list --env dev --parent gold --depth 1
```

## Delete an empty namespace

Only an empty namespace can be deleted: drop its tables, views and artifacts, and delete the
namespaces below it, first. Deleting it needs `DROP_NAMESPACE` on the namespace, and the grants
given on it are revoked. The command asks before it deletes; `--yes` answers for you:

<!-- source: docs/examples/organise-tables-in-namespaces/run.sh#delete -->
```bash
lakana ns delete gold.sales --env dev --yes
```

A namespace that is not empty is refused, and the sentence says what it holds:

- `gold.sales still holds 2 tables.` Drop them first (see
  [Drop and restore a table](drop-and-restore-a-table.md)).
- ``gold.sales still holds 1 artifact; drop each first (`lakana artifact delete`).``
- `gold.sales still holds 1 namespace.` Delete the namespaces below it first.
- `gold.sales is not empty; drop what it holds first.` It holds something you may not read; ask
  someone who may read it what it is.

**In the web interface,** choose the namespace in the Catalog's tree and **Delete namespace…**
under **Actions**. While the tree shows tables or namespaces below it, the item cannot be chosen
and the menu says "Only an empty namespace can be deleted."; a screen reader hears it when the menu
opens. The tree counts only the tables you may read, so the server may still refuse; the dialog
then shows its sentence, as above, and stays open. An artifact is dropped from its own page, with
**Drop…** under **Actions** (see
[Drop the whole artifact](delete-an-artifact-version.md#drop-the-whole-artifact)). The dialog asks "Delete namespace gold.sales?";
press **Delete the namespace**. From a browser the server asks for a passkey touch within the last
15 minutes: touch your passkey when the browser asks, and the delete is sent again.
Someone who signs in through the organisation's identity provider confirms there instead, then
presses the action again
([single sign-on](bring-your-team-onto-single-sign-on.md#what-linking-changes-for-a-person)). If the
touch fails, the dialog stays open with the reason and nothing is deleted. The Catalog then opens
the namespace above, or the environment, with fresh counts, and says "Deleted namespace gold.sales."

## Rename a namespace or a table

Renaming moves no data. Renaming a namespace gives its last part a new name; the namespaces,
tables, views and artifacts below it move with it. It needs `MANAGE_ENVIRONMENT`, since the grants
on the namespace and below it move to the new path:

<!-- source: docs/examples/organise-tables-in-namespaces/run.sh#rename-namespace -->
```bash
lakana ns rename gold.team --to people --env dev
```

A table, view or external table gets a new name in its own namespace. It needs `DROP_TABLE` on
the table and `CREATE_TABLE` on the new name:

<!-- source: docs/examples/organise-tables-in-namespaces/run.sh#rename-table -->
```bash
lakana table rename gold.people.orders --to sales_orders --env dev
```

A table keeps its grants, row filters, column masks and history; queries, views and project files
that name the old name must be changed to the new one. A table dropped from a renamed namespace,
or from one below it, moves too: within its undo period it is listed with `--dropped` and restored
under the new path. The new name follows the rules of a new
name (see [Create a namespace](#create-a-namespace)), and a name that is taken is refused. A table
that a deployed project builds is renamed in its project, in git, and deployed: the command
refuses it and names the file. There is no rename in the web interface.

### A name with a dot inside one part

Before dots in names were refused, a namespace or table could be named with a dot inside one part,
such as a namespace `le.gacy`. A dotted name splits on every dot, so no query can name a table
there: `le.gacy.orders` means the table `orders` in the namespace `gacy` below `le`. Such a
name must be renamed; everything else works meanwhile. Lakana tells you each one with the command
that renames it:

- the server's log at start, in one warning that lists them all;
- **Needs your attention** on Home, for an administrator: a row **Rename needed** per name, with
  its command;
- the refusal of a query or a preview of such a table, to anyone who may read it, which says that
  an administrator of the environment can run the command.

The command names each part as its own argument with `--parts`, so a part with a dot is named
exactly, and proposes the old part with `_` for each dot, such as
`lakana ns rename --parts le.gacy --to le_gacy --env dev` for the namespace `le.gacy` and
`lakana table rename --parts gold q1.v2 --to q1_v2 --env dev` for the table `q1.v2` in `gold`.

Choose another name after `--to` if you like. When a namespace and a namespace or table below it
both hold a dot, the outer one is listed first; the inner one is listed under its new path once
the outer one is renamed. After the rename, change the queries, views and project files that
named the table.

### A table name that ends in two underscores and a word

Lakana keeps table names that end in two underscores and a word, such as `x__params`, for tables
of its own, such as a model's [params and metrics](../reference/models.md). A new table, view,
external table or artifact with such a name is refused (`ends in two underscores and a word, which
Lakana keeps for its own tables`, with a name to use instead); `__` in the middle of a name, as in
`raw__orders_2024`, is fine. One created before the rule keeps working until 1.0.0. The server's
log at start lists each one, in one warning, with the command that renames it, such as
`lakana table rename --parts gold orders__old --to orders_old --env dev`. The rename keeps the
table's grants, row filters, column masks and history; then change the queries, views and project
files that named the old name. An artifact cannot be renamed: store it under a new name, then drop
the old one with `lakana artifact delete`.

## In a protected environment

A protected environment accepts writes only from runs of the deployed code (see
[Projects](projects.md#protected-environments-lockdown-and-break-glass)). To create or delete a
namespace there you need `MANAGE_ENVIRONMENT` as well, and a reason of 10 to 500 characters on one
line, which the audit log records:

<!-- source: docs/examples/organise-tables-in-namespaces/run.sh#protected-create -->
```bash
lakana ns create gold.finance --env prod --break-glass --reason "Quarter close needs a finance namespace"
```

<!-- source: docs/examples/organise-tables-in-namespaces/run.sh#protected-delete -->
```bash
lakana ns delete gold.finance --env prod --yes --break-glass --reason "Created in the wrong environment"
```

Each command warns that the write is audited. Without the two options the server refuses:
``Environment 'prod' is protected: only runs of the deployed project version may write. See `lakana run`.``

**In the web interface,** the **New namespace** and **Delete namespace** dialogs of a protected
environment ask "Why you break the protection of prod", the same reason `--reason` takes, and the
button can be pressed once it is given. A pasted reason stays on one line.

## Through the APIs

- **REST.** `POST /api/v1/environments/{env}/namespaces` with `{"path": "gold.sales",
  "properties": {}}` creates one; `GET /api/v1/environments/{env}/namespaces` lists them;
  `DELETE /api/v1/environments/{env}/namespaces/{path}` deletes one, and from the web interface asks
  for a passkey touch within the last 15 minutes (403 `step_up_required`), a token never does. In a
  protected environment the create takes `break_glass_reason` in its body, the delete as
  `?break_glass_reason=`. `GET /api/v1/tables/tree` says for each place what you may do there
  (see [Table list](../reference/table-list.md)).
- **SDK.** `client.namespaces.create(env, "gold.sales")`, `client.namespaces.list(env)`,
  `client.namespaces.rename(env, "gold.team", "people")`, `client.tables.rename(env,
  "gold.people.orders", "sales_orders")` and `client.namespaces.delete(env, "gold.sales")`, each
  with `break_glass_reason=` for a protected environment. A rename takes the name's parts as a
  list too, such as `["le.gacy"]`.
- **Renames.** `POST /api/v1/environments/{env}/namespace-renames` and `…/table-renames` name the
  old name by its parts, one string each, and answer the new dotted name.

## What the audit log records

`NAMESPACE_CREATED` for a namespace created, `NAMESPACE_DROPPED` for one deleted, with the
number of grants it revoked, `NAMESPACE_RENAMED` for one renamed, with the new path and the number
of namespace grants that moved, and `TABLE_RENAMED` for a table renamed, with its new name, by the person who did it, from the command line, the SDK or the web
interface alike. A write with a break-glass reason also records `BREAK_GLASS_WRITE` (see
[Export and keep the audit log](export-and-keep-the-audit-log.md)).
