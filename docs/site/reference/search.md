# Search

One search over the tables, columns, labels, descriptions, runs, principals and glossary terms of an environment: the
route, the matching and ranking rules, who sees what, the limits, the command, the SDK, and how the
columns of tables that existed before search are filled in. For the steps, see
[Find a table](../how-to/find-a-table.md).

## What is matched

| Kind | Matched against | `matched` is |
|---|---|---|
| `table` | the table's name, its name with the namespace (`silver.orders`), its shown label, its shown description, its declared grain; the key, name and synonyms of a glossary term that links it | `name`, `label`, `description`, `grain` or `term` |
| `column` | the column's name, its shown label, its shown description, the label and description of its measure; the key, name and synonyms of a glossary term that links it | `name`, `label`, `description`, `measure` or `term` |
| `run` | the run's id (four hex characters or more, with or without dashes), its job, its repository | `id`, `job` or `repository` |
| `principal` | the principal's name | `name` |
| `term` | the term's key, its shown name, its synonyms (main language always, translated ones in your languages), its definition | `name`, `synonym` or `definition` |

The *grain* is the sentence the table's asset header declares (`grain:`); a table that declares none
has no grain to match. Key columns are found as columns. The declared kind (`fact`, `dimension`,
`wide`, `staging`, `feature`) is not matched as text: to find the tables of one kind, filter with
`--model-kind` (`model_kind` over REST and in the SDK).

A table or column linked from a glossary term is found by that term's key, name and synonyms, not by its
definition, with `matched: term` and the term's key in `term`: "revenue" finds the term
`net_revenue`, the column `gold.fact_sales.net_amount` it links, and the tables it links as a
whole. The key finds them too: if the term `nrv` is named "Net revenue", searching `nrv` finds the table
it links, with the snippet "Net revenue". A term is found by the synonyms it *shows* you: those of its main language, then those of
your languages that come before the term's main language in your list (all of them when the main
language is not in your list). A translated name or definition is found only in the one language the term shows them in: the first of
those languages that has a translated name or definition, as `term show` picks it. With the languages
`de, fr`, a term whose `de` text is a definition and whose `fr` text is a name shows its main-language
name, so searching the `fr` name finds nothing by name; ask in `fr` alone to find it. The links are those the term declares, see
[Glossary](glossary.md).

A table is a managed table, an external table, a view or an artifact, as in the table listing
(`table_kind` is `TABLE`, `EXTERNAL`, `VIEW` or `ARTIFACT`). To search only tables, sorted and
paged, use the `q` parameter of the [table list](table-list.md). An artifact has no columns and no
description. The *shown* description is the edit if there is one, else the project's text
([Descriptions](descriptions.md)); a column's text is searched only while the column is in the
table's schema.

## Languages

Labels, descriptions, grains and measure texts are matched in two kinds of language
([Translations](translations.md)):

- **The main language**: the texts of the asset header (and their edits) always match, whatever
  language you read in.
- **Your languages**: a translated text matches only in your languages, chosen as for
  `table show`: `lang` (`--lang`), else your profile's language (`lakana me update --language`), else
  `Accept-Language`, else the instance's main language (`LAKANA_MAIN_LANGUAGE`). A regional tag
  also matches its language: `fr-CH` finds `fr` texts. The shown translation is the edit if there is
  one, else the translation file's text.

A translation in the table's own main language is never matched: it can only be left over from
before the main language changed, and `table show` does not show it either. Your other languages
all match, also those after the main language in your list (with `Accept-Language: en, fr` on a
table in English, a French label is found, though `table show` shows the English one).

Every table and column result carries `language`: the language of the text that matched (`fr`
for a French label, the table's main language for a header text) or `null` when its name matched,
and `translated`: `true` only for a translation. `lakana search` shows the language only for a
translation (`label [fr]`); a header text shows the field alone.
`matched` names the text that decided the rank: a table named `orders` with the label `Ord` is
found for `ord` by its label (an exact match), not by its name. A table or column is one result,
however many of its texts match: the best ranked one; at the same rank its name or a header text
first, then its texts in the order of your languages (`fr, de` reports `fr` when both match).
Physical names are never translated.

## Matching

Matching ignores case and finds the text anywhere. Case is ignored for ASCII letters on SQLite (local
mode) and for all letters on Postgres. `%`, `_` and `\` in the text match themselves. The
text is trimmed and must be 1 to 200 characters. A text with a control, format or surrogate character or
a line separator (such as NUL) is refused with `422`: no name or text holds one.

## Ranking and paging

Results are ordered by how well the name or a label matched: first exact matches, then names that
start with the text, then names that contain it, then results where only a description, grain or
measure text matched. The order of the results inside one of these four groups is not promised and
may change in any release; today it is the kind (tables, columns, runs, principals, terms), then
the name. Within one release the order is fixed, so paging shows every result once. A match in a grain ranks as a match in the description. A synonym of a term ranks like a name, and a term's key like its name (when both match equally, `name` is reported); the term's definition ranks like a description. This does not reorder different items. When the same table or column is found both by its own text and through one or more terms, it is one result, and its report is decided by the own text first, then by the smallest term key. A page has at most
`limit` results (1 to 1,000, 100 by default), and `next_cursor` continues the list
([Paging](lists.md#paging)). Both count only what you may read: a page is never short because of a result you
may not see.

## Who sees what

| Result | Needs |
|---|---|
| table, column | `READ_TABLE` on the table, asked per table as the table listing asks it (grants on the table, its namespace or the environment, and a task token's asset scope all count) |
| run | `READ_ENVIRONMENT` |
| principal | the right to list principals: `MANAGE_PRINCIPAL`, which the `ADMIN` role holds |
| term | `READ_ENVIRONMENT`; decided once, before the terms are looked for |
| table or column found by a term (`matched: term`) | `READ_TABLE` on the table, as above, and `READ_ENVIRONMENT`, because the hit carries the term's key |

A result you may not see is left out, never refused. A label, a description, a grain, a kind, a measure's label and description, and
every translation of them are matched and shown, even as a snippet, only for a table you may read: a label of a table you may
not read finds nothing, not even the table. A column mask hides a column's values, not its name or its texts, as in `table show`. An environment that does not exist is `404` for a caller who may read
environments; for anyone else the answer is an empty page, as for an environment that exists.

The search examines at most 5,000 candidate matches in the order above, and then stops; what it
found by then is the answer, and `next_cursor` is `null` when no further result was among them. A
candidate is one matching row, not one result: a table found by its name or header texts is one
candidate, and each matching translation of it one more, so a table found by its name and two
translations is three candidates, and the two repeats count against the 5,000 like a result you
may not read. A term is at most two candidates (its main-language texts and its translations), and
a table or column found through terms one more, however many terms link it and however many of
their words match. So a short, common text can miss results, also for a caller who
may read everything; a longer or more exact text finds them.

## Counts per kind

A search that shows one page of mixed results cannot say how many tables, columns or runs matched.
`GET /api/v1/environments/{env}/search/kinds?q=TEXT&per_kind=5&lang=` answers every kind, in the
order tables, columns, runs, people, terms, with the number of results of that kind you may read and
the first `per_kind` of them (1 to 20, 5 by default), ranked as the search ranks them. Counts stop at
100: a kind with more has `capped: true` and a `count` of 100, to be read "100 or more". When the
search stops at its 5,000 candidates, a kind is `capped` only if you had already read 100 of it;
any other kind keeps the count found so far, because the candidates examined include ones you may
not read and the count says nothing about them. To see more of
one kind, ask the search itself for that `kind`: it lists them from the first, in the same order.

Each kind comes with `searched`, which says whether you may find that kind here at all: runs and terms
need `READ_ENVIRONMENT`, people the right to list principals. A kind that was not searched has no
results and a count of 0, which says nothing about whether any exist; a screen leaves it out instead of
writing "0". A count counts only what you may read, so it tells you nothing a page of that kind would
not. A text with a hidden character, or a `per_kind` out of range, is `422`; an environment that does
not exist is `404` for a caller who may read environments.

The answer is `{"items": [{"kind": "table", "searched": true, "count": 2, "capped": false, "results": [...]}, ...], "next_cursor": null}`,
and each result has the fields of a search result.

## REST

`GET /api/v1/environments/{env}/search?q=TEXT&kind=&model_kind=&lang=&limit=&cursor=`

| Parameter | Meaning |
|---|---|
| `q` | Required. The text, 1 to 200 characters after trimming. |
| `kind` | Optional: `table`, `column`, `run`, `principal` or `term`. |
| `model_kind` | Optional: `fact`, `dimension`, `wide`, `staging` or `feature`. Only tables whose asset header declares this kind; columns, runs, principals and terms are left out. Another value is `422`. |
| `lang` | Optional: the language to match translated texts in, any case (`de`, `fr-CH`). Without it, your profile's language, then `Accept-Language`, then the instance's main language. A value that is not a language tag is `422` and names the tag. |
| `limit` | Results per page, 1 to 1,000 (100). |
| `cursor` | The `next_cursor` of the previous page, sent with the same `q`, `kind`, `model_kind` and `lang`. |

The answer is `{"items": [...], "next_cursor": ...}`. Every result has
`kind`, `name` (`silver.orders`, `silver.orders.status`, the run id, the principal's name, or the term's key),
`matched`, `snippet`, `language` and `translated`; the rest depends on the kind and is `null` (`false` for `translated`) otherwise.

| Kind | Further fields |
|---|---|
| `table` | `namespace`, `table`, `table_kind`, `model_kind` (the declared kind, else `null`) |
| `column` | `namespace`, `table`, `column`, `column_type` |
| `run` | `run_id`, `job`, `repository`, `status`, `started_at` (when it started, ISO 8601 in UTC; `null` for a run that has not started) |
| `principal` | `principal`, `principal_type` |
| `term` | `term` (the key), `repository`, `language`, `translated` |

`snippet` is set when `matched` is `label`, `description`, `grain` or `measure`, and for every term and every `matched: term` hit: at most 160 characters of that text around
the first hit. `language` is set on a table or column result that a text matched, and `translated` is `true` when that text is a translation rather than a header text (see [Languages](#languages)). A bad `q` (empty, too long, or with a hidden character),
`limit`, `cursor` or `kind` is `422` and says the range. `matched` may gain values in a later release; a client should treat
one it does not know as a match in a text.

## Command and SDK

`lakana search TEXT --by-kind [--lang LANG] [--env ENV]` counts the results of each kind (`100+` when more
than 100) and shows the first of each kind that has one, then names the command that lists one kind; it
does not take `--kind`, `--model-kind`, `--limit`, `--offset` or `--cursor`. `lakana search TEXT [--kind KIND] [--model-kind MODEL_KIND] [--lang LANG] [--limit N] [--cursor CURSOR] [--offset N] [--env ENV]` shows one page and, when more follow, the command for the next; a table that declares a kind shows it as `name [kind]`; a translated text shows its language after the field, `label [fr]`, while a text in the table's main language shows the field alone, `grain`; with `--output json`
it prints the results with every field in `items`, and `next_cursor`. `client.search(environment, q, kind=None, model_kind=None, limit=20, offset=0, cursor=None, lang=None)` returns a
`SearchPage` with `results` (`SearchHit` objects with the fields above), `limit`, `offset`,
`has_more` and `next_cursor`; pass `next_cursor` as `cursor` for the next page. It reads the pages up to `offset` for you, so to read many results page by the cursor. `client.search_kinds(environment, q, per_kind=5, lang=None)` returns `SearchKinds`, whose `kinds` are
`SearchKindGroup` objects with `kind`, `searched`, `count`, `capped` and `results`; against a server older than
this route it raises `lakana.errors.NotFound`.

## Where the columns come from

Search finds columns in the table `table_columns`, written in the same transaction as every change of
a schema: a created table, a commit that changes the schema (also through the Iceberg REST catalog),
an external table, and a created or replaced view. Tables that existed before search have none stored.
The worker fills them in its housekeeping sweep: up to 50 tables per pass, those with no columns
stored yet, in no fixed order. Views and external tables are read from the database; a managed table's
columns are read from its metadata file in object storage. The sweep runs every
`LAKANA_RUN__SWEEP_INTERVAL` seconds (3,600 by default), so 1,000 existing tables take about 20 hours;
a table whose columns are not stored yet is found by its name and description, but not by its columns.
With the sweeps switched off (`LAKANA_RUN__SWEEP_INTERVAL=0`) they are never filled in, except by the
table's next schema change. A table whose metadata cannot be read is logged and skipped.
