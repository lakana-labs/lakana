# Deep links

A deep link is an address in the web interface that you can store in another system: in an alert,
a ticket, a wiki page or a program. The four on this page are part of [the stability
promise](stability.md#deep-links). From v1.0.0 each keeps leading to the same thing in every 1.x
release.

## The addresses

Put the address of your Lakana server in front, as in
`https://lakana.example.com/catalog/prod/gold.sales/orders`.

| Opens | Address |
|---|---|
| A table | `/catalog/{environment}/{namespace}/{table}` |
| A run | `/jobs/{environment}/runs/{run_id}` |
| A query | `/queries/{environment}/runs/{query_id}` |
| A model version | `/models/{environment}/{namespace}/{model}/versions/{version}` |

A view, an external table and an artifact open at the address of a table.

## The parameters

| Parameter | What to write |
|---|---|
| `environment` | The environment's name, such as `prod`. |
| `namespace` | The namespace with its dots, such as `gold.sales`, as one part of the address. |
| `table` | The table's name, without the namespace. |
| `run_id` | The run's id: `id` in the output of `lakana --output json runs list` and in the REST API. |
| `query_id` | The query's id: `id` in the output of `lakana --output json query list` and in the REST API. |
| `model` | The model's name, without the namespace. |
| `version` | The version's number, such as `3`, or `current` for the newest version that is not deleted. |

Percent-encode each part on its own, as every address on the web needs it: a space becomes `%20`
and a `/` in a name becomes `%2F`. The dots of a namespace stay as they are.

## Who can open one

An address gives nobody access. Whoever opens it signs in first, and sees only what they may read
anyway. A name in an address is the name of today: after a table is renamed, the old address leads
to a page that says the table does not exist, and the new name's address works.

## What is not promised

Every other address in the web interface may change in any release, also one that you can bookmark
today: a tab's own address, a search with its text, a filtered list, a saved query. The same goes
for what comes after a `?` or a `#`, and for what the page shows and how. To read data from a
program, use the [REST API](rest-api.md), not the pages.
