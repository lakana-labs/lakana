# Reference

Reference states exact facts, to look up, and does not teach.

## Project files

- [`lakana.yaml`](lakana-yaml.md): defaults, requirements, jobs, notifications, check defaults, retries and per-environment overrides.
- [Project layout](project-layout.md): the files a deploy reads and the table names they give.
- [Asset front-matter](asset-front-matter.md): every key of the `/* lakana */` block of an asset.
- [Python assets](python-assets.md): the rules, what a deploy checks, what a task may do, failures and the operator's settings.
- [The ingest helpers](ingest.md): the `files`, `sql` and `rest` helpers of `lakana.ingest` that read what a connection declares and give an asset a table.
- [The access file](access-file.md): the format of the YAML file that lists groups, service accounts, grants, row filters, column masks and CI trust rules, its limits, the `export`, `plan`, `apply` and `status` commands and every error.

## SQL and queries

- [SQL in queries](sql-in-queries.md): lambdas, a column that is only `NULL`, and the functions a query may not call, with the message and the next step for each.
- [The result page](query-result-page.md): the JSON page of a query's result, with each cell cut to a size a screen can hold, its route, parameters and fields, and the preview that fills it.
- [Loading a local file](load.md): `lakana load` into the bronze layer, the formats it reads, the SDK, the REST route, who may load and every refusal.
- [Merging rows into a table](merge.md): the key, the counts, the first merge, the command, the SDK, the REST route, who may merge, every refusal, the audit event and the limits.
- [Keeping the history of a dimension](history.md): what `write: history` does on each run, the columns Lakana adds, what a run refuses, and how a fact points at the version valid when its row happened.
- [Feature tables](features.md): `kind: feature` with its entity key and its time, what the deploy refuses, the generated checks, and what "as of" a moment means.

## Catalog and tables

- [Table list](table-list.md): every table you may read across environments and namespaces, the two routes, their parameters and fields, the sorts, the cursor, who sees what, the SDK calls and the command.
- [Search](search.md): what is matched, the ranking, who sees what, the route, the command, the SDK and how the columns of existing tables are filled in.
- [Descriptions](descriptions.md): the two sources of a table's and a column's description, commands, SDK, REST routes, rights and audit events.
- [Translations](translations.md): the `translations/<language>.yaml` files, the main language, coverage hints and strict mode, the limits and every message a deploy gives.
- [Glossary](glossary.md): the files of a business glossary, the fields of a term, how terms link to tables and columns, commands, SDK and routes.
- [Metadata graph](graph.md): the nodes and edges of the graph, lineage and neighbours by REST, SDK and command, who sees what, paging and limits.
- [Artifacts](artifacts.md): the `@asset` options, limits, commands, SDK, REST routes, permissions and audit events of the artifact store.
- [Models](models.md): what a model version records, who may store it, what a reader sees of it, and its REST routes, SDK methods and audit event.

## Data quality and runs

- [Checks](checks.md): the files, the keys, every refusal at deploy, the outcomes, commands, routes, permissions and audit events of data quality checks.
- [Table health](table-health.md): the numbers of a table's snapshot, its last maintenance, the newest result of each check and who reads it; the fields, the rules, the settings, commands, SDK and routes.
- [Jobs](jobs.md): the triggers of a job, the fields of the job listing, routes, commands and SDK.
- [Runs, queries and deploys lists](lists.md): the filters, the order and the cursor of the three lists, the refusals, commands, SDK and routes.
- [Why did it fail?](why-did-it-fail.md): the stable failure codes of a task, what each means and what to do, where they appear and what old runs show.

## Access and connections

- [Grants, permissions, principals and groups](access.md): the grants list and its filters, a principal's permissions and how they are decided, searching principals and groups, the refusals, commands, SDK and routes.
- [CI trust rules and CI tokens](ci-trust-rules.md): which CI jobs may deploy with their OIDC ID token, the exchange, what a CI token may do, refusals, commands, SDK, routes and audit events.
- [Connections](connections.md): the kinds of source, their address, settings and secret keys, the limits, who may do what, commands, REST routes, SDK, audit events and errors.
- [Package indexes](package-indexes.md): the record, the sources a lock may name, commands, SDK, REST routes, permissions and audit events.

## Operations

- [Settings](settings.md): every `LAKANA_*` environment variable with its type, default, reader and description. Generated from the code.
- [The Compose bundle](compose-bundle.md): the keys of `.env`, the services and the settings an operator changes most.
- [Network settings of the worker](network-settings.md): git and webhook proxies and CA files.
- [Log events](log-events.md): the stable codes (`event=<code>`) of the log lines worth an alert, what each means and what to do.
- [Metrics](metrics.md): what the address `/metrics` tells a monitoring system: every metric with its labels, what it counts, and who may read it.
- [Usage records](usage.md): what each environment, repository, asset and table used per day: every figure, what it leaves out, how long it is kept and who may read it.

## Compatibility

- [The stability promise](stability.md): what Lakana promises about the REST API, the SDK, the command line, the project files, the settings, the stored formats and the deep links from v1.0.0, what counts as breaking on each, how a removal is announced, which versions work together and which names are reserved.
- [Tools for AI agents](mcp-tools.md): every tool of `lakana mcp serve` with its parameters and the fields of its answer, how answers are paged and cut, and the errors. Generated from the code.
- [Stored names](stored-names.md): every `lakana.*` name Lakana writes into a table's properties and snapshots, what it holds and who writes it.
- [Deep links](deep-links.md): the four addresses in the web interface that another system can store, with their parameters: a table, a run, a query and a model version.

## API reference

- [Command line](cli.md): every `lakana` command and sub-command with its arguments and options. Generated from the code.
- [Python SDK](sdk/index.md): every name the `lakana` package exports and every resource of the client, with the signature, parameters, return value and errors of each method. Generated from the code.
- [The REST API as a contract](rest-api.md): the platform API and the Iceberg REST catalog, what Lakana promises about the API (the other surfaces: [The stability promise](stability.md)), what counts as breaking, how deprecations are announced, the page of each area of the API, and where to get the [OpenAPI document](openapi.json) (the area pages and the document are generated from the code).

Pages are added here as they are written.
