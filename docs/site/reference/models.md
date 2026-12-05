# Models

This page lists what Lakana records about a trained model, who may store and read it, and every
REST route, SDK method and audit event of the model registry, to look up. After reading it you can
say what a model version holds, why it can be trusted, and what a reader sees of it.

A **model version** is a trained model file together with what it learned from. You keep a model
so that a scoring asset can load it later and so that you can answer "what was this model trained
on?" months after the run. The file alone cannot answer that; the record beside it can.

A **model** is an [artifact](artifacts.md) whose versions each carry that record. There is no
separate store: its name is a catalog name like `models.churn_model`, its versions are artifact
versions with numbers, files, a run and a commit, and its file is downloaded with
`lakana artifact download` like any artifact's. What makes it a model is the record, and who may
store it.

Training a model in a Python asset, `@asset(output="model")` with `lakana.Model`, is being added
in a later release, together with loading a model and scoring with it. Until then no model
version exists, and the routes below list none.

## What a version records

Every field is written when the version is stored and never changes afterwards.

| Field | What it says |
|---|---|
| `format` | How the file is stored: `skops` (scikit-learn), `lightgbm` (LightGBM's text format), `xgboost` (XGBoost's JSON) or `pickle`. |
| `runs_code` | Whether loading the file runs code that the file carries. `true` exactly for `pickle`. Lakana sets it from the format; nothing a run sends changes it. |
| `library`, `library_version` | The library that made the model and its version, for example `scikit-learn` and `1.5.2`; `null` when not known. |
| `model_class` | The model's class, for example `sklearn.pipeline.Pipeline`. For `xgboost` it is one of `xgboost.Booster`, `xgboost.XGBClassifier`, `xgboost.XGBRegressor` and `xgboost.XGBRanker`. |
| `features` | The columns the model takes, in order, each with its `name` and its `type` in the training data (`null` when not known). At most 2,000. |
| `training_sets` | Each training set the model learned from: the function `parameter`, the `spine` table and its `time` column, and its feature `tables`, each with its `key`, its `time` column and the `columns` taken. |
| `inputs` | Each input of the asset that trained it: the `parameter`, the input's `name` (a table, an artifact, or a training set's spine), its `kind` (`table`, `artifact` or `training_set`), the `snapshots` its reads saw and, for an artifact, the `version` read. |
| `restricted` | The tables on which a row filter or column mask applied while the model was trained, so the model learned from part of the data. |
| `params` | The training settings the run recorded: a text of at most 1,000 characters, a whole number, a finite number or true/false each. At most 256. |
| `metrics` | The scores the run recorded, each a finite number. At most 256. |

The names of params and metrics are 1 to 128 letters, digits or `_ . : / -`, starting with a
letter, digit or `_`.

**Snapshots.** `snapshots` names each Iceberg table that a read of the training task reached,
also a table read through a view, with the snapshot that read saw. A write to the table later
changes nothing here: the version keeps pointing at exactly the data it learned from. The
lineage edges from the training tables to the version record the same snapshots.

## Who may store a version

Only a run of the asset that trains the model stores a version. The run's task token, bound to
that one attempt, sends the file through the artifact upload and then the model's own commit with
the record. Everyone else is refused:

- `lakana artifact upload` to a model's name, and the artifact commit route, answer
  ``` `models.churn_model` is a model: a run of the asset that trains it stores its versions, with their training record. To store a file by hand, use another artifact name.```
  To someone who may not read the model, the answer does not say that it is one:
  `Versions of this artifact are stored only by a run of the asset that produces it. To store a file by hand, use another artifact name.`
- The model commit route answers anyone but that task
  `A model version is stored by a run of the asset that trains it (@asset(output="model")), which records what it was trained on; it cannot be stored by hand.`
- A task of another asset may not touch the model at all: a task only writes its own asset.

So "who may store a model version" is exactly "who may deploy the asset that trains it". To bring
a model file you already have, write an asset that loads it and returns it as a model.

The server checks the record before it stores anything. It reads every query that the training
run's task read itself, whatever the record names: `restricted` lists every table a row filter or
column mask applied to in any of them, and the lineage takes their snapshots. What the record says
about the data is only which of those reads belongs to which input; each must be a read of this
very run, and may have read only that input's tables (for a view, the tables behind it; for a
training set, its spine and feature tables). A read the record leaves out is counted under the one
input whose tables it read. A single query across two inputs (a join of both) cannot be recorded
under either; it is counted only for `restricted` and the lineage, as is a left-out read that fits
several inputs. A training set must name the tables, and each feature table the key
and time column, that the deployed project version records for it.
The refusals:

| Refusal | When |
|---|---|
| `Query run <id> is not a read of this task attempt; a model records only what its own task read.` | A query run that does not exist, failed, wrote, or was submitted by another attempt or by a person. |
| ``Parameter `<name>` is not an input or a training set the deployed asset declares; a model records only the reads of its own inputs.`` | The record names reads of a parameter the asset does not declare. |
| ``Query run <id> read <table>, which input `<parameter>` does not read; record each read under the input it read.`` | A read is recorded under an input whose tables it did not read. |
| ``Training set `<parameter>` names other tables than the deployed project version records for it; deploy again and rerun.`` | The spine, the time column, the feature tables, or a feature table's key or time column differ from the deployed ones. |
| ``Task '<asset>' trains a model and stores its versions with their training record; this task's lakana package is older than the server. Lock the project with the lakana of the server's release and deploy again.`` | A model task used the plain artifact commit. |
| `format must be one of skops, lightgbm, xgboost or pickle, not <value>.` | An unknown format. |
| `model_class <value> is not one Lakana restores for format xgboost; it restores xgboost.Booster, xgboost.XGBClassifier, xgboost.XGBRegressor and xgboost.XGBRanker.` | An XGBoost class outside that list. |
| `The version records <count> <what>; at most <limit> can be stored with one version.` | Too many params, metrics, features, training sets, feature tables, key columns (32) or columns (2,000) of a feature table, or reads. |
| `<param or metric> name <name> must be 1 to 128 letters, digits or _ . : / -, starting with a letter, digit or _.` | A name outside the pattern. |
| `Training set <parameter> names feature table <table> twice; name each feature table once.` | A feature table listed twice in one training set. |
| `metric <name> is <value>; a metric must be a finite number.` | A metric that is `nan`, infinite, a text or true/false. |
| `param <name> must be a text of at most 1000 characters, a whole number, a finite number or true/false.` | A param value outside those. |

A refused commit stores nothing, and the upload stays open, so a corrected commit can still use it.
A commit that is repeated after its answer was lost returns the version the first one stored.

## What a reader sees

`READ_TABLE` on the model lets you list it and read its versions with their records; its file is
downloaded through the artifact routes with the same permission. What a record names is filtered
for you, on every route and in every SDK method:

- **A table is named only to a reader who may read it.** An input whose table you may not read is
  left out, and so is a snapshot of such a table, a feature table of a training set, and a whole
  training set whose spine you may not read. Nothing says that something was left out.
- **`restricted` is shown only to a reader who may see policies** (`MANAGE_POLICY`, as for the
  policy listings) and only for tables that reader may read. Everyone else gets `[]`, the same as
  when no row filter or column mask applied, so a reader never learns from a model that a policy
  exists on a table.
- **The features are shown to every reader of the model.** They are the columns the model takes,
  which a scoring asset needs, and a file in most formats holds them anyway.
- A task token sees no run identifiers (`task_run_id`, `run_id`, `project_version_id` are
  `null`), as for an artifact.

A model a reader may not read answers 403 with the same text as a model that does not exist. An
artifact that is not a model answers 404:
`models.notes is an artifact, not a model; see lakana artifact versions list.`

## What deleting keeps

A model version is deleted like an artifact version: by hand with `lakana artifact versions
delete`, or by the asset's `keep_versions` when a run stores a new one. The file goes, and the
record stays: what the model learned from and how it scored is history that later versions are
compared against. A deleted version still appears in the version list with its `deleted_at`, and
its record can be read, but its file can no longer be downloaded. Dropping the model removes its
records with it.

## REST

Five routes under `/api/v1/environments/{env}`. `{path}` is the namespace and `{name}` the model.
The file's begin, blobs and download are the [artifact routes](artifacts.md#rest).

| Method and path | Action | Required permission |
|---|---|---|
| `POST /namespaces/{path}/models/{name}/uploads/{upload_id}/commit` | Turn a complete artifact upload into the model's next version, with the record in the body as `{"record": {...}, "sources": [...]}`. Answers the version (201). | The bound task token of a run of the asset that trains the model, with `WRITE_TABLE` |
| `GET /models` (optional `namespace`, `limit`, `cursor` queries) | List the models you may read: `{items: [{name, namespace, uuid, current_version, versions, latest_format, runs_code_versions, defined_by}], next_cursor}`. `limit` is 1 to 200 (default 100). | `READ_ENVIRONMENT`, then `READ_TABLE` for each |
| `GET /namespaces/{path}/models/{name}` | Show one model. | `READ_TABLE` |
| `GET /namespaces/{path}/models/{name}/versions` | List the versions with their records, newest first, deleted ones included, without files and features. | `READ_TABLE` |
| `GET /namespaces/{path}/models/{name}/versions/{version}` | Show one version with its files, features and record; `{version}` is a number or `current` (the highest live model version). | `READ_TABLE` |

A version has every field of an artifact version and the fields of [What a version
records](#what-a-version-records). `current_version` of a model is its highest live version that
carries a record. The request body is limited like every JSON body (1 MiB by default).

## SDK

`client.models`, in the Python SDK:

| Method | What it does |
|---|---|
| `list(environment, namespace=None, *, limit=None, cursor=None)` | One page of the models you may read, as `ModelInfo`. `list_page` also returns the next cursor; `iter` walks every page. |
| `get(environment, qualified_name)` | One model, as `ModelInfo`. |
| `versions(environment, qualified_name)` | The versions, newest first, as `ModelVersion` without features and files. |
| `version(environment, qualified_name, version=None)` | One version with its files, features and record; the current one when `version` is `None`. |
| `store(environment, qualified_name, path, *, record, sources=None)` | Store a model file with its record. Only the task harness of a model asset calls it; anyone else is refused. |

A `ModelVersion` has `artifact` (the `ArtifactVersion`, with its files and run), `version`,
`format`, `runs_code`, `library`, `library_version`, `model_class`, `features`,
`feature_names`, `training_sets`, `inputs`, `restricted`, `params` and `metrics`. Every method is
listed with its parameters and errors in the [SDK reference](sdk/models.md).

## Audit events

Storing a version records two events in one transaction: the artifact's own
`ARTIFACT_VERSION_ADDED` (see [Artifacts](artifacts.md#audit-events)) and:

| Event | When | Detail |
|---|---|---|
| `MODEL_VERSION_ADDED` | A model version is stored. | `artifact`, `version`, `format`, `runs_code`, `library`, `task_run_id`, `commit_sha`, `principal` |

`runs_code` and `principal` say who stored a version that runs code when loaded. Deleting a
version or dropping the model records the artifact's events.
