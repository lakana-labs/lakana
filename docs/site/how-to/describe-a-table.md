# Describe a table

After this guide a table and its columns carry a description that people see in `lakana table show`
and through the REST API. You know where the text comes from, how to change it by hand, and how to
go back to the text in your project. You need a table (see [Getting started](../tutorials/getting-started.md))
and to own it or to hold the right to drop it, which the data engineer and admin roles include.

A table has two possible descriptions, and Lakana shows one of them:

- **The project's text.** It is the `description:` and `columns:` of the asset's header. Every
  deploy publishes it, so git stays the place where the text is kept up to date.
- **An edit.** It is a text you set with `lakana table describe`. It is shown instead of the
  project's text, and a deploy never replaces it.

The same holds for each column.

## Write the text in the project

Put `description:` and `columns:` in the header of the asset that builds the table:

<!-- source: docs/examples/describe-a-table/project/assets/silver/orders.sql -->
```sql
/* lakana
description: One row per customer order.
columns:
  id: The order's number.
  status: Where the order stands.
*/
SELECT id, status FROM bronze.orders
```

A deploy writes these texts onto the table, and onto its columns, as the project's text. A table
the project builds is described as soon as the first run creates it. A column that the header does
not name has no project text.

## Change a description by hand

Name the table as `namespace.table`, and add `--column` to describe one of its columns:

<!-- source: docs/examples/describe-a-table/run.sh#describe -->
```bash
lakana table describe silver.orders --text "One row per customer order, whatever its state."
lakana table describe silver.orders --column status --text "open, shipped or cancelled."
```

A description is at most 4,000 characters and is not blank. A longer one is refused with the limit
and a request to write a shorter one. A column must be in the table's schema now.

`lakana table show` shows the table's text, whether it is your edit or the project's, and the text of
each column:

<!-- source: docs/examples/describe-a-table/run.sh#get -->
```bash
lakana table show silver.orders
```

With `--output json` the answer also says where each text came from: `description_source` is
`edited` for your text and `project` for the header's.

When the project's [glossary](../reference/glossary.md) links the table, or one of its columns, to a
term, `lakana table show` ends the columns with a `Terms:` section: the terms of the table first,
then `column: term id — name` for each column. You see it if you may read the environment as well as
the table; without that right the section is left out.

To see what depends on a table or one of its columns, and how it joins other tables, see
[Find what a change breaks](find-what-a-change-breaks.md).

## In the web interface

On the table's page, **Edit** beside the description on the Overview tab, and **Edit** on a column's
row on the Columns tab, open the same fields as the command: a **Label** and a **Description**, each
with Save and Cancel. One column's editor is open at a time: while it is, the other columns' Edit
buttons wait, and the open one keeps your text until you save or cancel.

- **Who sees Edit.** The table's owner and anyone who holds `DROP_TABLE` on it. Everyone else sees
  no Edit button at all. If the server refuses a save for that reason, it says so next to the field.
  The page then reads again what you may do; if you may no longer edit, Edit goes away once you
  press Cancel.
- **The limits.** A description has at most 4,000 characters and a label at most 100, on one line.
  A count such as "3,812 of 4,000" appears when you are close to the limit; it counts the text
  without the blanks around it, as the server does. A blank text is refused
  before it is sent, and so is one over the limit, with the number of characters it has. When the
  server refuses a text, your words stay in the field next to the reason, so nothing is lost.
- **Save, Cancel and Escape.** Save sends only the field you changed, and does nothing when you
  changed none. Cancel and Escape close the fields without a request. Afterwards focus is back on
  **Edit**, so a keyboard works without searching for its place.
- **Back to the text from Git.** Once a text was edited here, the page says "Edited here" and
  shows **Back to the text from Git**. It removes your edits, so that the project's text shows
  again, as `--reset` does.
- **A deploy keeps an edit.** The page says so beside an edited text: a deploy never replaces a
  text edited here. Only **Back to the text from Git**, or `--reset`, brings the project's text
  back.
- **The language.** Each field is saved in the language the page shows it in. The label and the
  description can be in different languages, such as an English label above a German description
  when the label has no German translation yet: the label is then saved in English and the
  description in German. When the table has texts in more than one language, each field names its
  language, such as "Label (English)" and "Description (German)", and **Back to the text from
  Git** removes the edits in those languages only. A label shown in the table's main language is
  reset there, so every reader whose language has no label of its own sees the change, not only
  readers of the description's language. When the table has no text in your language yet,
  the page shows and edits the table's main language and tells those who may edit.
- **Two people at once.** Whoever saves last wins: the page does not warn that someone saved
  before you did, and after your save it shows what the server holds. Look at the text again before
  you save a long edit someone else may be changing.

## Go back to the project's text

`--reset` removes your edits of the description and the label, so the project's texts show again. A
table the project does not describe then shows no description.

<!-- source: docs/examples/describe-a-table/run.sh#reset -->
```bash
lakana table describe silver.orders --reset
lakana table describe silver.orders --column status --reset
```

## Who may change a description

The table's owner, which is whoever created it, and anyone who holds `DROP_TABLE` on it. Changing a
table's or a column's text also needs the right to read the table. A refusal is recorded in the audit log like any
other. Every change is recorded as `TABLE_DESCRIBED` or `COLUMN_DESCRIBED`; the record holds the table,
the column and the length of the edit before and after, not the text. The facts of the routes, the
SDK and the audit events are in [Descriptions](../reference/descriptions.md).

## See a table's model

A table's model is what the header of the asset that builds it declares: its `kind`, its `grain`,
its `key` and its `references` (see [Model fields](../reference/asset-front-matter.md#model-fields-kind-grain-key-and-references)).
Only the header sets it: a deploy writes it, and neither a command nor the REST API changes it.
Here a fact declares its grain, its key and the dimensions its `store_id` and `sku` point at
([Declare a table's model](declare-a-tables-model.md) walks through writing one):

<!-- source: docs/examples/see-a-tables-model/project/assets/gold/fact_sales.sql -->
```sql
/* lakana
description: Sales per store, product and day.
kind: fact
grain: One row per store, product and calendar day.
key: [date, store_id, sku]
references:
  store_id: gold.dim_store
  sku: gold.dim_product
checks:
  references: warn
*/
SELECT date, store_id, sku, SUM(amount) AS amount
FROM bronze.sales
GROUP BY date, store_id, sku
```

After a deploy and a run, `lakana table show` shows the model after the columns, with the newest
result of each check the header generates:

<!-- source: docs/examples/see-a-tables-model/run.sh#get -->
```bash
lakana table show gold.fact_sales --env dev
```

<!-- output: see-a-tables-model#get -->
```text
┌───────────────────┬──────────────────────────────────────────────────────────────────────────────┐
│ name              │ fact_sales                                                                   │
│ namespace         │ gold                                                                         │
│ kind              │ TABLE                                                                        │
│ state             │ published                                                                    │
│ uuid              │ 3fb55062-12fc-432f-afa8-8554d088d2f6                                         │
│ metadata_location │ file:///home/you/.local/share/lakana/local/lake/dev/managed/gold/fact_sales… │
└───────────────────┴──────────────────────────────────────────────────────────────────────────────┘
Defined in: shop/assets/gold/fact_sales.sql
Description (from the project): Sales per store, product and day.
┏━━━━━━━━━━┳━━━━━━━━━━━━━━━┳━━━━━━━━━━┳━━━━━━━━━━━━━┳━━━━━━━━━━━━━━━━━━━━┓
┃ name     ┃ type          ┃ nullable ┃ description ┃ description_source ┃
┡━━━━━━━━━━╇━━━━━━━━━━━━━━━╇━━━━━━━━━━╇━━━━━━━━━━━━━╇━━━━━━━━━━━━━━━━━━━━┩
│ date     │ date          │ True     │             │                    │
│ store_id │ int           │ True     │             │                    │
│ sku      │ string        │ True     │             │                    │
│ amount   │ decimal(38,1) │ True     │             │                    │
└──────────┴───────────────┴──────────┴─────────────┴────────────────────┘
Model: fact
Grain: One row per store, product and calendar day.
Key: date, store_id, sku
  sku → gold.dim_product.sku (exists)
  store_id → gold.dim_store.store_id (exists)
┏━━━━━━━━━━━━━━━━━━━━━━━━━━┳━━━━━━━━┳━━━━━━━━━━━━━━┳━━━━━━━━━━━━━━━━━━━━━━━━━━━┓
┃ check                    ┃ state  ┃ failing_rows ┃ finished_at               ┃
┡━━━━━━━━━━━━━━━━━━━━━━━━━━╇━━━━━━━━╇━━━━━━━━━━━━━━╇━━━━━━━━━━━━━━━━━━━━━━━━━━━┩
│ key_not_null (generated) │ passed │ 0            │ 2026-10-29T20:19:56+00:00 │
│ key_unique (generated)   │ passed │ 0            │ 2026-10-29T20:19:56+00:00 │
│ ref_sku (generated)      │ passed │ 0            │ 2026-10-29T20:19:56+00:00 │
│ ref_store_id (generated) │ passed │ 0            │ 2026-10-29T20:19:56+00:00 │
└──────────────────────────┴────────┴──────────────┴───────────────────────────┘
```

Each reference says whether its target table exists now (`exists` or `missing`). `Key: none —
grain not checked` stands for `key: none`. A table whose header declares no model has no Model
block, and `model` is `null` in `--output json`. A fact or wide table that declares measures lists
them under `Measures:`, one line each: the column, its aggregation, its additivity, its unit or
currency and its label ([Declare the measures](declare-a-tables-model.md#declare-the-measures)).

`lakana table references` shows both directions: what the table references, and which tables
reference it. These are the references the model declares, not lineage: lineage is how data
flowed, references are what the model says relates. The table page's References tab shows the
same (see [Open a table](open-a-table.md#references)).

<!-- source: docs/examples/see-a-tables-model/run.sh#references -->
```bash
lakana table references gold.dim_store --env dev
```

<!-- output: see-a-tables-model#references -->
```text
References: none.
Referenced by:
┏━━━━━━━━━━━━━━━━━┳━━━━━━━━━━┳━━━━━━━━━━━━━━━┓
┃ table           ┃ column   ┃ target_column ┃
┡━━━━━━━━━━━━━━━━━╇━━━━━━━━━━╇━━━━━━━━━━━━━━━┩
│ gold.fact_sales │ store_id │ store_id      │
└─────────────────┴──────────┴───────────────┘
```

To list only the tables of one kind, add `--model-kind` with `fact`, `dimension`, `wide`, `staging` or
`feature`; any other value is refused with the five kinds:

<!-- source: docs/examples/see-a-tables-model/run.sh#list -->
```bash
lakana table list gold --model-kind fact --env dev
```

<!-- output: see-a-tables-model#list -->
```text
┏━━━━━━━━━━━━┳━━━━━━━━━━━┳━━━━━━━┳━━━━━━━━━━━┳━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━┓
┃ name       ┃ namespace ┃ kind  ┃ state     ┃ uuid                                 ┃
┡━━━━━━━━━━━━╇━━━━━━━━━━━╇━━━━━━━╇━━━━━━━━━━━╇━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━┩
│ fact_sales │ gold      │ TABLE │ published │ 29cfdd97-5629-47e5-a919-d4f3866dd47a │
└────────────┴───────────┴───────┴───────────┴──────────────────────────────────────┘
```

In the SDK the same is `client.tables.get(env, name).model`,
`client.tables.references(env, name)` and `client.tables.list(env, namespace, model_kind="fact")`;
over REST it is `model` in the table's body, `GET .../tables/{name}/references` and
`?model_kind=fact` on the listing.

**What you see depends on what you may read.** You need to be able to read the table. A reference
to a table you may not read is not listed: `lakana table show` says how many there are
(`1 more reference to a table you cannot read`), and so does `hidden_references` in the body.
The same holds for the tables that reference this one (`3 more from tables you cannot read`,
`hidden_incoming`). A hidden reference never says whether its target exists, and neither does its
generated check. A result of a `ref_<column>` check is hidden also when the target its run
checked is one you may not read, even if the header now points the reference at a table you may
read; the next run replaces it. The `ref_<column>` check of a reference to a table you may not read is not
shown anywhere: not in the Model block, `lakana table health`, `lakana check list`,
`lakana runs show` or `lakana run`, nor in their REST and SDK answers. In its place they say how
many were left out (`1 check of a reference to a table you cannot read is not shown.`;
`hidden_checks` on table health and on each task of a run, `hidden` on a page of check results),
and `lakana check rows` for such a check answers as for a check the run does not have. A task's
message (the `error` column of `lakana runs show` and `lakana run`, and each attempt's message in
`lakana runs logs`) leaves such a check and its row count out, and says nothing of it when no other
check is left to mention. A message that names such a check in a way that cannot be taken apart
is replaced by ``This task's message is not shown: it names a check of a reference to a table you
cannot read. The checks you may see are listed with the task.``; the checks it lists are still in
`lakana runs show` and `lakana check list`. Key checks and hand-written checks are shown as before.
The note of a table that was kept or not published (`lakana table show`) names only the checks you
may see. The free-text log of a task (`lakana runs logs`) is the same for everyone who reads the
run, so it never shows the outcome or row count of a `ref_<column>` check (``check ref_store_id:
outcome withheld from the log; see `lakana runs show RUN --env ENV` ``), and its `error:` line leaves such checks out. Notifications of a
failed job never name one; they say `A reference check failed; see lakana runs show …`. Only the
audit log, which only an administrator (or a reviewer given `READ_AUDIT_LOG`) of the whole instance
reads, names such a check with its row count. A task's wait reason in `lakana runs show` names only the upstream tables you may read
and counts the others (`Waiting for upstream tasks: silver.a and 1 table you may not read.`).

**References follow names.** A reference names its target as the header writes it, so it is
listed with whichever table has that name now, as the reference's generated check reads it. A
table renamed through the Iceberg REST catalog (an engine's `ALTER TABLE … RENAME`) is no longer
the target of the references to its old name, and a new table that takes the old name is. The
renamed table keeps the model its header gave it under the old name, listed under its new name,
until it is dropped; the project builds a new table under the old name, with the model again. A
table restored with `lakana table undrop` gets back the model it had when it was dropped, with its
references. A deploy while the table was dropped could not write onto it, so the model can be
older than the header until the next deploy; restored under another name (`--as`), it stays
as after a rename. When no project builds the table any more, nothing replaces the restored model:
it stays until the table is dropped again.
