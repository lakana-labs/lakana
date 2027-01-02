# Table list

Every table you may read, across environments and namespaces, in one list: the two routes, every
query parameter and field, the sorts, the cursor, who sees what, the SDK calls and the command.
For the steps, see [Find a table](../how-to/find-a-table.md#browse-every-table-you-may-read).

## The routes

| Route | Answers |
|---|---|
| `GET /api/v1/tables` | One page of the tables you may read, filtered, searched and sorted. |
| `GET /api/v1/tables/tree` | How many tables you may read there are in each environment and namespace. |

Both need a signed-in caller (`401` otherwise) and take no environment in the path.

## The query parameters of the list

| Parameter | Default | Meaning |
|---|---|---|
| `environment` | every environment you may read | Only this environment. If it does not exist: a `404` when you may read environments (`READ_ENVIRONMENT`), otherwise an empty page, as for one that exists. |
| `namespace` | every namespace | Only this namespace and the ones beneath it, dotted: `gold` lists `gold` and `gold.sales`, not `golden`. Letter case counts, on SQLite as on PostgreSQL: `gold` does not list `Gold`. Every character means itself. |
| `q` | no search | Only tables whose name, label, description or grain, or a column's name, label, description or measure, contains this text, in any letter case. 1 to 200 characters after trimming. `%`, `_` and `\` match themselves. The rules are those of [Search](search.md). |
| `name` | any name | Only tables whose own name contains this text; a namespace, a column, a label or a description never matches it. The case of A to Z is ignored; that of other letters (`Ä` and `ä`) only on PostgreSQL, as far as its locale folds them, and not on SQLite. 1 to 255 characters after trimming, the longest a table's name may be. `%`, `_` and `\` match themselves. The web interface's table pickers ask with it. |
| `model_kind` | any | Only tables whose asset header declares this kind: `fact`, `dimension`, `wide`, `staging` or `feature`. |
| `sort` | `name` | What to sort by: `name`, `owner`, `health`, `rows`, `size`, `last_write`, `last_read` or `created`. |
| `order` | by sort | `asc` or `desc`. |
| `limit` | `100` | Tables per page, 1 to 1,000. |
| `cursor` | first page | The `next_cursor` of the previous page. |
| `lang` | your profile's language | The language in which translated texts are matched, as in [Search](search.md#languages). |

A value that is not valid is a `422` that names the choices or the range. A NUL character in
`environment`, `namespace`, `q` or `name` is refused.

## The fields of a table

The answer is `{"items": [...], "next_cursor": ..., "capped": ...}`. An item has:

| Field | Type | Meaning |
|---|---|---|
| `environment` | text | Its environment. |
| `namespace` | text | Its namespace, dotted. |
| `name` | text | Its name. |
| `uuid` | text | Its id. |
| `kind` | text | `TABLE`, `EXTERNAL`, `VIEW` or `ARTIFACT`. |
| `model_kind` | text or `null` | The `kind` its asset header declares. |
| `state` | text | `not_published` or `kept` for a managed table so marked (see [Check your data](../how-to/check-your-data.md)); `published` otherwise. |
| `owner` | object or `null` | `{"name", "kind"}` of the principal that owns it; `null` when that principal was deleted. |
| `created_at` | time | When it was created. |
| `row_count` | integer or `null` | Its rows, as stored with the last write. |
| `size_bytes` | integer or `null` | The size of its data files. `null` whenever `last_write_at` is `null`: a table without a snapshot, a view, an external table and an artifact have no size. |
| `last_write_at` | time or `null` | When its current snapshot was committed. |
| `last_read_at` | time or `null` | When a succeeded query last read it. |
| `readers_7d` | integer | How many principals read it in the last 7 UTC days, today included. Never who. |
| `health_summary` | object | Its health in one word: `state` (`failing`, `warning`, `healthy` or `not_judged`), `item`, `text` and `others`, how many other findings the word leaves out. See [Table health](table-health.md#the-health-in-one-word). |
| `match` | object or `null` | With `q`, what matched: `kind` (`table` or `column`), `matched` (the field), and for a column `column` and `column_type`, for a text the `snippet` and its `language` and whether it is a `translated` text. |
| `defined_by` | object or `null` | `{"repository", "path"}` of the deployed project file that builds it, when a project declares it as a table or view and it is one. Only git may remove such a table. `null` otherwise. See [What you may do with a table](#what-you-may-do-with-a-table). |
| `actions` | list of text | What your rights allow on it: `drop`, `rebuild`, `maintain`, `set_retention`. See [What you may do with a table](#what-you-may-do-with-a-table). |

A table whose figures are not known yet shows them as `null`; it is listed all the same. On an
instance that has just been upgraded, the worker fills them in within its next sweeps.

## What you may do with a table

`GET .../tables/{name}`, a namespace's table list and this list give every table two more fields:
`actions` and `defined_by`. With them a client can show the right buttons without asking the
server about each table.

`actions` lists what your rights allow, by kind:

| Word | Means | Needs | Kinds |
|---|---|---|---|
| `drop` | `lakana table delete`; for an artifact, `lakana artifact delete` | `DROP_TABLE` on the table | every kind |
| `rebuild` | `lakana table rebuild` | `DROP_TABLE` on the table and `RUN` on the environment, and a current deployment must declare the name | table, view, external table |
| `maintain` | `lakana table maintain` and `lakana table compact` | `MAINTAIN_TABLE` on the table | managed table |
| `set_retention` | `lakana table retention` | you own the table, or `WRITE_TABLE` on it | managed table |

An artifact offers only `drop`, the same as in its own list (see [Artifacts](artifacts.md#rest)),
so a row offers the same in every list.

`defined_by` says what git owns. When it is set, a deployed project builds the table and a drop is
refused, even though `drop` is in `actions`. Remove the asset from the project and deploy, or
rebuild the table from git. Anyone who may read the table sees `defined_by`: the repository and the
file's path, never the file's text.

The web interface follows these rules:

- It offers an action only when its word is in `actions`.
- When `defined_by` is set, it shows Drop dimmed and disabled, with "Drop is off:", the file, and the way to drop it from Orphans.
- It shows Rebuild only when `rebuild` is in `actions`.

The server still checks every request. An action in `actions` can be refused for another reason,
for example:

- a project defines the table;
- the environment is protected, and you give no break-glass reason;
- you have not touched your passkey in the last 15 minutes;
- a retention that makes the table expire sooner needs `DROP_TABLE` as well.

The answers of `POST .../tables` (create) and `POST .../tables/{name}/undrop` carry both fields
too. A restore can bring back a table a project declares, so its answer can have `defined_by`. You
may create or restore a table without being allowed to read it; you then get `defined_by` `null`.

`lakana table show NAME` prints `Defined in: REPOSITORY/PATH` for a table or view a project builds.
In the SDK, `Table.defined_by` and `TableListItem.defined_by` are a `DefinedBy` or `None`, and
`actions` is a tuple of the words. An older server sends neither field; you then get `None` and
`()`.

## The sorts

| `sort` | Sorts by | Default order |
|---|---|---|
| `name` | name, then namespace, then environment | `asc` |
| `owner` | the owner's name | `asc` |
| `health` | the stored health word, the worst first (see below) | `asc` |
| `rows` | `row_count` | `desc` |
| `size` | `size_bytes` | `desc` |
| `last_write` | `last_write_at` | `desc` |
| `last_read` | `last_read_at` | `desc` |
| `created` | `created_at` | `desc` |

A table with no value for the key comes last, in either order. Ties are broken in a fixed order.

The `health` sort uses the word stored with each table, which leaves out the checks a model
table generates for its references to other tables. The word shown in `health_summary` is always
yours: it adds the failing reference checks you may see, and a table whose stored word is "Not
judged" is "Healthy" for you when a reference check you may see passed. So a table whose shown
word differs because of such a check can sit among tables with another word.

## Paging

A page has at most `limit` tables. When more follow, `next_cursor` holds an opaque text; send it
as `cursor` with the same filters and sort to get the next page. It is `null` on the last page. A
cursor that is not valid for the request is a `422`: start again without
it.

While the list does not change, the pages neither repeat nor skip a table. A table whose sort key
changes while you page can move: sorted by `last_read`, a table read in the meantime moves to the
front, and you miss it on the later pages; sorted by `rows`, `size` or `health`, a write or a
check can move a table back onto a page you will read again. To see the list as it is now, start
again without `cursor`.

`capped` is `true` when the search text stopped early: it reads at most 5,000 candidates (a
table, and each of its columns that matches, is one candidate), counting only tables you may
read, and a further table you may read matched. Candidates left that are only more texts of tables
already listed do not set it. Narrow the text, or add `namespace` or `environment`.

## The tree

`GET /api/v1/tables/tree` answers `{"count", "environments": [{"name", "count", "actions",
"namespaces": [{"path", "count", "actions"}]}]}`. A count is what the list answers for the same
filter without a search text: a namespace counts the tables in it and beneath it, an environment
all of its tables, and `count` at the top every environment. Only tables you may read are
counted. An environment is shown if you may read it or any table in it, and a namespace if you
may read the namespaces of its environment or any table in or beneath it.

`actions` says what your rights allow at that place, as the rows' `actions` do for a table:

| Word | Means | Needs | On |
|---|---|---|---|
| `create_namespace` | `lakana ns create`, in the environment or beneath the namespace | `CREATE_NAMESPACE` on the environment or the namespace | environment, namespace |
| `create_external_table` | `lakana table create-external`, in the namespace | `CREATE_TABLE` on the namespace | namespace |
| `drop` | `lakana ns delete` | `DROP_NAMESPACE` on the namespace | namespace |

The words are rights only. They say nothing about protection, git ownership or whether the
namespace is empty, and the server decides every request again: an offered action can still be
refused. The rights of the whole tree are asked in one batch and write no audit event.

## Who sees what

A table is listed only if you may read it (`READ_TABLE` on the table, its namespace or its
environment, or a task token's asset scope). What you may not read is left out, never refused: the
list does not say that anything is missing, counts no hidden table, and records no denied
attempt. Reading the list writes no audit event.

Everyone who may read a table sees its owner, when it was last read and how many principals read
it in the last 7 days, never who read it. Who read it is for the administrator
([Table health](table-health.md#readers)).

The health word is the one you may see: a check of a model table that tells of a table you may not
read is left out of your word.

## In the SDK

`client.catalog.list(...)` returns one `TableListPage` (`items`, `next_cursor`, `capped`);
`client.catalog.iter(...)` yields every `TableListItem` across the pages; `client.catalog.tree()`
returns a `TableTree`. They take the parameters above as keyword arguments (`environment`,
`namespace`, `q`, `name`, `model_kind`, `sort`, `order`, `limit`, `cursor` and `lang`; `iter` has no
`cursor`).

```python
import lakana

client = lakana.Client()

# The ten tables written most recently, anywhere you may read.
page = client.catalog.list(sort="last_write", limit=10)
for item in page.items:
    print(item.environment, item.namespace, item.name, item.health_summary.text)

# Every table in silver or beneath it that mentions "order".
for item in client.catalog.iter(namespace="silver", q="order"):
    print(item.name, item.match.matched if item.match else "")

tree = client.catalog.tree()
print(tree.count, [(env.name, env.count) for env in tree.environments])
```

Over REST, the same request is a `GET` of `/api/v1/tables` with the parameters in the query and
your token as `Authorization: Bearer TOKEN`. The answer for `?q=order&limit=1`:

```json
{
  "items": [
    {
      "environment": "dev",
      "namespace": "silver",
      "name": "orders",
      "uuid": "6d2c3e1a-0c2b-4a2e-9a55-2f3f6a1b7c11",
      "kind": "TABLE",
      "model_kind": null,
      "state": "published",
      "owner": {"name": "ada", "kind": "USER"},
      "created_at": "2026-11-01T08:00:00Z",
      "row_count": 1200,
      "size_bytes": 48211,
      "last_write_at": "2026-11-10T08:00:00Z",
      "last_read_at": "2026-11-11T09:30:00Z",
      "readers_7d": 3,
      "health_summary": {"state": "healthy", "item": "healthy", "text": "Healthy", "others": 0},
      "defined_by": {"repository": "analytics", "path": "assets/silver/orders.sql"},
      "actions": ["drop", "rebuild", "maintain", "set_retention"],
      "match": {
        "kind": "table",
        "matched": "name",
        "column": null,
        "column_type": null,
        "snippet": null,
        "language": null,
        "translated": false
      }
    }
  ],
  "next_cursor": "eyJ2IjoxfQ",
  "capped": false
}
```

## On the command line

`lakana table list` without a namespace lists across namespaces, in the environment you pass with
`--env` or your profile's, or in every environment with `--all-environments`:

<!-- source: docs/examples/find-a-table/run.sh#table-list-search -->
```bash
lakana table list --search order --under silver
```

| Option | Meaning |
|---|---|
| `--search TEXT` | The `q` parameter. A `match` column says what matched. |
| `--name TEXT` | The `name` parameter: the table's own name only. |
| `--under NAMESPACE` | The `namespace` parameter: this namespace and the ones beneath it. |
| `--all-environments` | Every environment you may read; cannot be combined with `--env`. |
| `--model-kind KIND` | The `model_kind` parameter. |
| `--sort KEY`, `--order asc\|desc` | The `sort` and `order` parameters. |
| `--limit N` | Tables per page, 1 to 1,000; 100 by default. |
| `--cursor TEXT` | The cursor of the previous page. The command prints the full command for the next page. |
| `--lang LANG` | The `lang` parameter: the language in which `--search` matches translated texts. |

The columns are `name`, `namespace`, `environment`, `kind`, `owner`, `health` (the word, and
`(+N)` for N other findings), `rows`, `size`, `last_write` and `last_read` (UTC), and `match` with
`--search`. A value that is not known is shown as nothing. On a narrow terminal the least useful
columns are left out, and a line says how to see them; `--output json` has every field of the
table above. When the search stopped early (`capped`), a line on standard error says so and how to
narrow it, with `--under` or a longer `--search` text.

With a namespace, `lakana table list NAMESPACE` keeps its own columns and `--dropped`, and takes
`--model-kind` and `--lang` too; `--search`, `--under`, `--all-environments`, `--sort`, `--order`,
`--limit` and `--cursor` belong to the list across namespaces, and the command refuses them with
a namespace and says which to leave out.
