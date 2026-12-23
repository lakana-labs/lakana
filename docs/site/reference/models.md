# Models

This page lists what Lakana records about a trained model, who may store and read it, and every
REST route, SDK method and audit event of the model registry, to look up. After reading it you can
say what a model version holds, why it can be trusted, and what a reader sees of it.

A **model version** is a trained model file together with what it learned from. You keep a model
so that a scoring asset can load it later and so that you can answer "what was this model trained
on?" months after the run. The file alone cannot answer that; the record beside it can.

A **model** is an [artifact](artifacts.md) whose versions each carry that record. There is no
separate store: its name is a catalog name like `gold.churn_model`, its versions are artifact
versions with numbers, files, a run and a commit, and its file is downloaded with
`lakana artifact download` like any artifact's. What makes it a model is the record, and who may
store it. Its params and metrics are also rows of two tables beside it, which you query in SQL
([Params and metrics in SQL](#params-and-metrics-in-sql)).

A Python asset trains a model with `@asset(output="model")` and returns `lakana.Model`
([Storing a version](#storing-a-version)). A scoring asset names the model as an input and gets it
loaded ([Loading a model](#loading-a-model)), with the rows to score joined to exactly its
features ([Scoring sets](#scoring-sets)), and may pin a version ([Pinned
versions](#pinned-versions)) or a [pointer](#pointers) such as `champion`, with a challenger
scored in [shadow](#shadow-scoring) and the two [compared](#comparing-versions). `lakana model list` and `lakana model show` show the models, and
`lakana model version list` and `lakana model version show` their versions and records. A walk-through: [Train a model and score with its
features](../how-to/train-and-score-a-model.md).

## Storing a version

An asset declared with `output="model"` returns the trained model wrapped in `lakana.Model`. Each
run stores it as the model's next version, with its record:

```python
import polars as pl
from sklearn.linear_model import LogisticRegression

import lakana
from lakana import asset


@asset(
    inputs={
        "train": lakana.training_set(
            spine="gold.churn_spine", features=["gold.customer_features"]
        )
    },
    output="model",
    keep_versions=10,
)
def churn_model(train: pl.DataFrame) -> lakana.Model:
    """Who is likely to stop ordering in the next 30 days."""
    features = ["tenure_days", "orders_90d"]
    model = LogisticRegression(C=1.0).fit(train.select(features), train["churned"])
    lakana.log_metrics(train_accuracy=model.score(train.select(features), train["churned"]))
    return lakana.Model(model, params={"C": 1.0}, features=features)
```

A model asset follows every rule of an [artifact asset](artifacts.md): no table arguments
(`write`, `key`, `kind`, `columns` and the rest are refused with the artifact's words),
`keep_versions` allowed, the same layer rules, and no `yield`. Its name is the model's name. What
is different: the function returns `lakana.Model(...)` instead of a path, `lakana.output_dir()`
is not available in it, the version is stored with its record, and the model lives under
`bronze`, `silver` or `gold`, because its params and metrics are tables in its namespace. A model
elsewhere is refused at deploy:
`a model's params and metrics are written to the tables models.churn__params and models.churn__metrics, and tables live under bronze, silver or gold; put the model under one of them, such as gold.churn`.

**`lakana.Model(model, *, params=None, format=None, features=None)`**

| Argument | What it is |
|---|---|
| `model` | The trained model. |
| `params` | The training settings to record, by name. Each value is a text of at most 1,000 characters, a whole number, a finite number or `True`/`False`. |
| `format` | `skops`, `skops-arrow`, `lightgbm`, `xgboost` or `pickle`. Leave it out to choose by the model's type. |
| `features` | The columns the model takes, in order. Leave it out to take every feature column of the asset's one training set; name them to take fewer, or with several training sets, or without one. |

`lakana.Model` checks what the server would refuse (the format, each param's name and value, a
list of distinct feature names) and raises `ValueError` inside the function, so the traceback
points at the line.

**Formats.** The format is chosen by the package the model's class was defined in, never by
reading the model:

| The model comes from | Format | The file of the version |
|---|---|---|
| scikit-learn (an estimator or a pipeline) | `skops` | `model.skops` |
| statsforecast or sktime (a fitted forecaster) | `skops-arrow` | `model.skops-arrow.zip` |
| LightGBM (a `Booster`, or a scikit-learn wrapper such as `LGBMClassifier`, stored as its booster) | `lightgbm` | `model.txt` |
| XGBoost (a `Booster`, `XGBClassifier`, `XGBRegressor` or `XGBRanker`) | `xgboost` | `model.json` |
| anything else, with `format="pickle"` | `pickle` | `model.pkl` |

The file is exactly what the library reads back, so `lakana artifact download` gives a file you
can load yourself. `skops-arrow` is the exception: only Lakana puts its two halves together. A LightGBM scikit-learn wrapper comes back as a `lightgbm.Booster` (`predict`
works, `predict_proba` does not); an XGBoost scikit-learn class comes back as its own class.
`pickle` marks the version `runs_code: true`: loading it runs code the file carries, so store a
model as pickle only when no safe format fits.

**Models that hold pandas data.** A fitted forecaster keeps the dates and values it was trained
on, as pandas objects, which skops alone cannot store. `skops-arrow` stores the model with skops and
each pandas index, series and frame beside it as Arrow data, in one zip file. Frequencies come back
as they were and time zones by their name (`Europe/Berlin`, `UTC`, `+02:00`), so the next forecast
date is right. Only a frequency on one level of a `MultiIndex` is not kept. Any other model that keeps pandas
data, such as a scikit-learn pipeline with a DataFrame in it, can ask for it with
`format="skops-arrow"`.

The file is loaded once when it is stored, and compared with your model. What would not load, or
would come back as something else, is refused then, with its place in the model: a text column that
also holds numbers or `nan` in place of `None`, a subclass of DataFrame, a dict whose keys differ
only in their type (`1` and `"1"`). A model that holds more than 2 GiB unpacked is refused too.

**A stored forecaster carries its past values.** Whoever may read a model can read everything in
its file. A fitted statsforecast or sktime model holds the series it was trained on, so its readers
see those values without the table's [column masks](../how-to/mask-a-column.md) and [row
filters](../how-to/filter-rows.md). This holds for every format, pickle included. Give
`READ_TABLE` on such a model only to those who may see the values.

Lakana brings no model library: list `skops` (with `scikit-learn`, `statsforecast` or `sktime`),
`lightgbm` or `xgboost` in your project's own dependencies, next to `lakana[assets]`. A format whose
library the task cannot import fails the run, naming the package to add. `skops-arrow` needs skops
0.16 or newer.

**Types skops does not trust.** skops loads only the types it knows. A model that holds a type of
your own (a transformer in your `src/`, for example) is refused when it is stored, unless your
`lakana.yaml` lists it under [`models.skops_trusted`](lakana-yaml.md#models). The consumer checks
the list of its own project again before it loads the file.

For `skops-arrow`, Lakana itself trusts a short list of forecasting types, each reviewed for what a
crafted file could make it do. One forecaster needs nothing in `models.skops_trusted`:
statsforecast's `SeasonalNaive`, trained on pandas data. Every other one is refused with the names
of its types, sktime's forecasters and statsforecast's `AutoARIMA`, `AutoETS`, `AutoTheta`,
`AutoCES` and `MSTL` among them. So are a model trained on polars data, a business-day frequency
given as a pandas offset, and an sktime model of several series. A type is not trusted when it does
not check its state, or was not reviewed. List it when you trust everyone who can store a version
of the model, as you would for pickle:

```yaml title="lakana.yaml"
models:
  skops_trusted: [statsforecast.models.AutoETS]
```

[Forecast with statsforecast](../how-to/forecast-with-statsforecast.md) is a complete example.

The review holds for the versions it read: statsforecast 2.1, pandas 2.3 and 3.1. With another
version in your project even the types Lakana trusts have to be listed; the message names them and
the versions.

**Metrics and params while the function runs.** `lakana.log_metrics({"auc": 0.91})` (or
`lakana.log_metrics(auc=0.91)`) and `lakana.log_params(...)` record values on the version the task
stores. Each name may be given once per run: a metric logged twice, or a param given both in
`log_params` and in `Model(params=...)`, is refused. They are available only while a model
asset's function runs as a task.

**What is recorded without further code.** The record of [What a version
records](#what-a-version-records): the training set's tables with the snapshots its reads saw, the
feature list with each column's type as the training set's result had it (a feature without a
training set has the type `null`), the format, library, version and class, the params and
metrics, and the version's run and commit. A feature table taken whole (`features=["gold.t"]`)
is read with its columns named, as the catalog lists them when the task starts, and the record
names exactly those columns.

**What fails, and how.** Each message is the task's error, at the phase shown:

| Message | Phase | What to do |
|---|---|---|
| `an asset with output="model" returns lakana.Model(...), got <type>` | `validate` | Return `lakana.Model(model, ...)`. |
| `Lakana has no safe format for a <type> (from <module>); convert it to a scikit-learn, LightGBM, XGBoost, statsforecast or sktime model, or store it with lakana.Model(model, format="pickle"), which marks the version as code that runs when it is loaded` | `validate` | Use a model of one of those libraries, or opt into pickle. |
| ``format '<format>' needs the package <package>, which the task environment cannot import; add <package> to the project's dependencies and run `uv lock` `` | `validate` | Add the package and lock again. |
| `format '<format>' stores a <library> model, but the asset returned a <type> (from <module>); return the <library> model itself, or choose another format` | `validate` | Return the model the format stores, or leave `format` out. |
| `the model holds types that skops loads only when trusted: <types>. If you trust them, add them to models.skops_trusted in lakana.yaml and deploy; otherwise build the model from types skops knows` | `validate` | List the types, or use types skops knows. The message may go on: `Lakana trusts <types> by itself only with <library> <versions>; the task environment has <version>`: list the types, or lock a version named there. |
| `the <type> (from <module>) cannot be stored as skops-arrow: <reason>. Change the model, or store it with lakana.Model(model, format="pickle"), which marks the version as code that runs when it is loaded` | `validate` | Change what the reason names, or opt into pickle. |
| ``format 'skops-arrow' needs skops 0.16 or newer; the task environment has <version>. Raise it in the project's dependencies and run `uv lock` `` | `validate` | Raise skops and lock again. |
| `features= names <names>, which training set '<parameter>' does not give; name columns of its feature tables: <columns>` | `validate` | Name columns of the training set's feature tables. |
| `features= names <names>, which none of the training sets gives; name columns of their feature tables: <columns>` | `validate` | The same, with several training sets. |
| `the asset has <count> training sets; say which columns the model uses with lakana.Model(model, features=[...])` | `validate` | Name the features. |
| `param '<name>' is given twice; log each param once per run` | `validate` (or `function`, from `log_params`) | Give each param once. |
| `lakana.log_metrics() and lakana.log_params() are available only while an asset declared with output="model" runs as a task` | `function` | Log only inside a model asset. |
| A refusal of the server ([Who may store a version](#who-may-store-a-version), [Params and metrics in SQL](#params-and-metrics-in-sql)) | `upload` | As the refusal says. A refusal that another attempt may not meet (the columns of a read not found, storage not reachable) is retried; the others fail the run. |

The upload phase follows the rules of an artifact's upload (the commit is retried while its answer
is lost, and a refused upload is withdrawn).

## Loading a model

A Python asset that names a model as an input gets it loaded, as `lakana.Model`:

```python
import polars as pl

import lakana
from lakana import asset


@asset(inputs={"model": "gold.churn_model", "customers": "silver.customers"})
def churn_scores(model: lakana.Model, customers: pl.DataFrame) -> pl.DataFrame:
    x = customers.select(model.feature_names).to_numpy()
    return customers.select("customer_id").with_columns(
        churn_score=pl.Series(model.model.predict_proba(x)[:, 1])
    )
```

An input is a model when the asset it names declares `output="model"` (in this project, or in
another repository's current deploy) or the name has a model version; the deploy records its kind
as `model` and the project deploys manifest version 17. The parameter receives:

| Attribute | What it is |
|---|---|
| `model` | The loaded model, as its library builds it. |
| `features` | The version's features, in the order the model takes them, as `lakana.Feature(name, type)`. |
| `feature_names` | Their names. |
| `version` | The version loaded. |
| `params`, `metrics` | The version's params and metrics. |
| `format` | `skops`, `skops-arrow`, `lightgbm`, `xgboost` or `pickle`. |
| `runs_code` | `True` for a version stored with pickle. |

**Which version.** A plain name such as `"gold.churn_model"` reads the latest version: the one a
task of the same run stored, else the current one (the highest live model version), as for an
[artifact input](artifacts.md). `"gold.churn_model@7"` reads version 7 ([Pinned
versions](#pinned-versions)) and `"gold.churn_model@champion"` the version the pointer `champion`
names ([Scoring by pointer](#scoring-by-pointer)). A version stored as a plain artifact (before the
name was a model) is not loaded.

**How it is loaded.** The reader is the version's recorded format, never another: skops for
`skops`, skops and Arrow for `skops-arrow`, `lightgbm.Booster(model_file=...)` for `lightgbm` (a LightGBM scikit-learn wrapper comes
back as a `Booster`), the recorded class for `xgboost` when it is `Booster`, `XGBClassifier`,
`XGBRegressor` or `XGBRanker` (any other recorded class loads as a `Booster`), and pickle for
`pickle`. A `skops` or `skops-arrow` file is checked first against the reading project's own
[`models.skops_trusted`](lakana-yaml.md#models), whatever the trainer's project trusted; nothing in the file is built before that. A pickle
version is loaded only when the reading project's `lakana.yaml` lists the model under
[`models.load_pickle`](lakana-yaml.md#models); without it the task fails before the file is
fetched.

The reading project lists the library in its own dependencies, as the training one does. When
the installed version of the library is not the one the version was trained with, the task's log
says so once and the model is loaded: ``gold.churn_model version 3 was trained with scikit-learn
1.5.2; this task has 1.6.0``.

**What fails, and how.** Each message is the task's error, at phase `inputs`; none is retried:

| Message | What to do |
|---|---|
| `<name> version <version> is stored with pickle, which runs code when it is loaded. If you trust everyone who can deploy the asset that trains it, add <name> to models.load_pickle in this project's lakana.yaml and deploy` | Opt in, or train the model in a safe format. |
| ``loading <name> version <version> (<format>) needs the package <package>; add it to the project's dependencies and run `uv lock` `` | Add the package and lock again. |
| `loading <name> version <version>: the model holds types that skops loads only when trusted: <types>. ...` | List the types in this project's `models.skops_trusted`. |
| `loading <name> version <version> (<format>) failed: <reason>` | The library could not read the file; train the model again. |
| `<name> version <version> is not one model file; it cannot be loaded as a model` | A version of a model is one file; train the model again. |
| `<name> version <version> is stored in a format this lakana does not know (<format>); lock the project with the lakana of the server's release and deploy again` | Nothing is imported for it; lock with the server's release. |

Before the task starts, the worker fails it for good (`upstream_missing` or `code_changed`) with:

| Message | Code |
|---|---|
| `<name> has no version yet; run the asset that produces it` | `upstream_missing` |
| `<name> version <version> was stored as a plain artifact, not as a model; run the asset that trains it again` | `upstream_missing` |
| `<name> version <version>, which input '<parameter>' pins, does not exist or was deleted; pin a version that exists and deploy` | `code_changed` |
| ``<name> has no pointer `<pointer>` in <env>; set it under environments.<env>.models.pointers in the lakana.yaml of the repository that trains it, and deploy that repository`` | `upstream_missing` |
| ``<name> version <version>, which pointer `<pointer>` names in <env>, was deleted; set the pointer to a version that exists and deploy`` | `code_changed` |

## Scoring sets

`lakana.scoring_set(spine=..., model=..., time=None)` is an input that joins the rows to score to
exactly the features of the model version the task loads, with the [point-in-time
join](features.md#the-joins-rules) of a training set:

<!-- source: docs/examples/model-registry/project/assets/gold/churn_scores.py -->
```python
import polars as pl

import lakana
from lakana import asset


@asset(
    inputs={
        "model": "gold.churn_model",
        "rows": lakana.scoring_set(spine="silver.customers", model="model"),
    }
)
def churn_scores(model: lakana.Model, rows: pl.DataFrame) -> pl.DataFrame:
    """Each customer's chance to stop ordering, by the current churn model."""
    x = rows.select(model.feature_names).to_numpy()
    return rows.select("customer_id").with_columns(
        churn_score=pl.Series(model.model.predict_proba(x)[:, 1]),
        model_version=pl.lit(model.version),
    )
```

| Argument | What it is |
|---|---|
| `spine` | The table or view with one row to score per row. It has the key columns of the model's feature tables. |
| `model` | The parameter of the asset's model input. |
| `time` | The spine's column that holds each row's time; leave it out to score every row as of the run's time (when the run was scheduled, else when it started). |

The function's parameter receives every column of the spine and then the version's feature
columns, in the model's order. It may be wrapped in `lakana.batched(...)` to arrive in batches.

**Frozen at deploy.** The deploy takes the feature tables of the model's declared training set
(this project's, or the one another repository's current deploy records) and writes them into the
scoring asset's manifest entry. The DAG runs them first, the [layer rules](lakana-yaml.md#layers)
judge them as inputs, and the task's token reads them and nothing else. At run time the worker
places each feature of the loaded version in the table its record names, checks that the table
is one the deploy froze (with the same key and time) and that the column is still in it, and
builds the join with exactly those columns.

**The deploy refuses:**

| Message | Why |
|---|---|
| ``Scoring set `<parameter>`: input `<model parameter>` reads `<name>`, which is not a model, or you may not read it; name the input of an asset declared with output="model" in model=, or ask for READ_TABLE on it.`` | `model=` names an input that is no model. |
| ``Scoring set `<parameter>`: `<name>` is not trained from a training set, so Lakana cannot join its features; read the rows to score as a plain input and select model.feature_names.`` | The model asset declares no training set. |
| ``Scoring set `<parameter>`: `<name>` is trained from <n> training sets, so Lakana cannot tell which features to join; read the rows to score as a plain input and select model.feature_names.`` | The model asset declares several. |
| ``Scoring set `<parameter>`: spine `<spine>` does not exist in environment `<env>`, or you may not read it; build it first, or ask for READ_TABLE on it.`` | The spine is missing or unreadable. |
| ``Scoring set `<parameter>`: `<spine>` has no column `<column>`, the key of the feature table `<table>` that `<name>` was trained on; give the spine the column.`` | The spine lacks a key column. |
| ``Scoring set `<parameter>`: you may not read every feature table `<name>` was trained on; ask for READ_TABLE on the tables of its training set.`` | A feature table the deployer may not read; it is not named, nor is its key. Checked before any message that names a feature table. |
| ``Scoring set `<parameter>`: `<spine>` has a column `<column>`, and so do the features of `<name>`; the scoring set would hold it twice: rename the column in the spine's asset, or score from a spine without it.`` | A spine column named like a feature column, ignoring case, when the deploy knows both tables' columns. |
| ``Training set `<parameter>` of `<model>` reads `<table>`, which scores with this model; a model's own predictions cannot be its features: remove `<table>` from the training set.`` | A model trained on its own scores, at the model's deploy: in this project, or one hop into another repository. |
| ``` `<model>` is trained on `<table>`, the table this asset writes (training set `<parameter>`); a model's own predictions cannot be its features: stop reading `<model>` here, or ask its owners to remove `<table>` from its training set.``` | The same loop at the deploy of an asset that reads a model of another repository, plainly or through a scoring set; the training set is that repository's to change. |

`model=` that is no input of the asset, and the spine and time rules of `training_set`, are
refused by `lakana.scoring_set` and `@asset` themselves, with the same words at deploy.

Each refusal of a scoring set but the one for an input that is no model tells that the input
is a model, and those about the spine or the feature tables tell whether they exist, what they
are or lack, and which columns a feature table taken whole has. A reader of the failed deploy
who may not read the model, the spine or those feature tables (other than the project's own
tables) is shown the line for an input that is no model in its place, in the same order, so a
missing table reads as one they may not read. As the feature tables are checked before the
spine, every refusal about the spine tells of them too; the one about a model trained on its own scores is
left out for them.

**At run time** the task fails for good (`code_changed`) when the loaded version does not fit
what the deploy froze:

| Message | What to do |
|---|---|
| `<name> version <version> was trained on <table>, which this deploy of <asset> does not read; deploy the repository of <asset> again so that its scoring set reads the features of this version` | Deploy the scoring repository again after the model's training set changed. A table the run principal may not read is not named: `... was trained on a table this deploy of <asset> does not read; ...`. |
| `<name> version <version> was trained on <table>.<column>, which <table> no longer has; restore the column, or train the model again without it` | As it says. |
| `<name> version <version> takes the feature <column>, which no table of its training set gives, so Lakana cannot join it; train the model again from a training set` | The version was trained without a training set. |
| ``Scoring set `<parameter>`: `<spine>` has no column `<column>`, the key of the feature table `<table>` that `<name>` version <version> was trained on; give the spine the column.`` | A [pointer](#scoring-by-pointer) names a version trained on a feature table the deploy did not check against the spine; give the spine the column, or point at another version. A table the run principal may not read is not named: ``Scoring set `<parameter>`: `<spine>` lacks a key column of a feature table that `<name>` version <version> was trained on; give the spine the key columns of that version's feature tables.`` |

A spine column that the version's features hold too (a column added since the deploy, or one the
deploy could not see) fails the task for good at phase `inputs`: ``Scoring set `<parameter>`:
column `<column>` appears more than once (from the spine and the model's features); rename the
column in the spine's asset, or score from a spine without it``.

A failed read names the scoring set's tables:
`reading input 'rows' (scoring set of gold.customer_features, silver.customers) failed: ...`. The
written table's lineage names the model at its version and every table of the scoring set.

## Pinned versions

A model input may name one version: `inputs={"model": "gold.churn_model@7"}`. The deploy refuses
a number that is not a live model version in the environment it deploys to:

``Input `model` pins version 7 of `gold.churn_model`, which `prod` does not have as a live model
version; `lakana artifact versions list gold.churn_model --env prod` shows which exist. Version
numbers belong to one environment.``

Version numbers count per environment: version 7 in `dev` and version 7 in `prod` are two
different models, so a pin copied from one environment to another either names a version that
environment has or fails the deploy. Only a model input may be pinned (``Input `<parameter>` pins
version <n> of `<name>`, which is not a model, or you may not read it; only a model input may be
pinned: remove "@<n>".``). A reader of the failed deploy who may not read the model is shown
this line in place of the one for a missing version, so the deploy's error does not tell them
the name is a model. A pinned version deleted after the deploy fails the task (see [Loading a
model](#loading-a-model)). To read the version an environment names, rather than one number,
read a [pointer](#scoring-by-pointer).

`lakana.model_input("gold.churn_model", version=7)` is the same as `"gold.churn_model@7"`. Anything
after `@` that is neither a number nor a pointer name is refused by `@asset` and the deploy:
``input 'model': write a model input as "<model>@<number>" for a version or "<model>@<pointer>"
for a pointer, such as "gold.churn_model@7" or "gold.churn_model@champion"; '<value>' is
neither``.

## Pointers

A pointer names one version of a model in one environment: `champion`, `challenger` or any name
you choose. The project that trains the model sets them in its `lakana.yaml`, under the
environment ([`models.pointers`](lakana-yaml.md#models)):

```yaml
environments:
  prod:
    models:
      pointers:
        gold.churn_model: {champion: 3, challenger: 5}
```

Promoting a model is a commit and a deploy: change `challenger: 5` to `champion: 5` and deploy.
Rolling back is a revert of that commit and a deploy. The pointers live in git with the rest of
the project, so a review of the commit is a review of the promotion.

**What the deploy checks.** Each pointer must be on a model a Python asset of the deployed
repository trains (`output="model"`); a project that only reads the model cannot set its pointers,
so a model has one champion per environment:

``Pointer `champion` names `gold.churn_model`, which no asset of this repository trains; set
pointers in the repository that trains it.``

The version must be a live model version in the environment deployed to. A missing or deleted
version, a plain artifact version, and a model you may not read are refused with the same words:

``Pointer `champion` of `gold.churn_model` names version 9, which prod does not have as a live
model version; `lakana model version list gold.churn_model --env prod` shows which exist.``

A dry run checks the same. The deploy checks the versions again while it records them, so a
version deleted in between is caught there and nothing of the deploy is recorded. A refusal that
names a model, here and for A/B tests below (also one of `lakana.yaml` itself, such as a pointer
name, too many pointers or a repeated key under `environments.<env>.models.pointers.<model>`,
or under the top-level `models:`, which is refused),
is shown in the failed deploy's error only to the one who deployed and to a reader who may read
the model, as a line about a table you may not read is; to anyone else it is left out. A
refusal that may quote another name is shown only to the one who deployed. In `lakana.yaml` that
is a refusal at or below a key that is not one word, other than the model's own name under
`pointers` or `ab_tests` (a word holds only letters, digits, `_` and
`-`, never a dot, so `Champion` is one and `gold.other` is not), such as
`split: {gold.other: 10%}` below a model or a stray `models: {gold.churn: …}`; at or below a key
that is not text (`!!binary …`, a number) or is a mapping or a list; and of a value refused for
its tag (`gold.churn_model: {champion: !!int gold.other}`). The same rule holds for the YAML
refusals of an asset's `/* lakana */` header, a glossary file and a translation file. A refused
merge key (`<<`) quotes no name and is not withheld. Two
pointers on one version (`champion: 5, challenger: 5`, as just after a promotion) are both recorded, and
the deploy warns.

**What the deploy records.** Every move is kept: when each pointer was set, the version it named,
the commit and the project version of the deploy that set it, who deployed it, and when and by
whom a later deploy, rollback or undeploy replaced it. A deploy, and a dry run before it, lists its moves; `lakana deploy` prints them:

<!-- output -->
```text
Model pointers:
  gold.churn_model champion: 3 → 5
  gold.churn_model challenger: set to 6
```

Each move is one `MODEL_POINTER_MOVED` audit event ([Audit events](#audit-events)), and the
deploy's answer has them as `pointer_moves`: `{model, pointer, from, to, change}`, where `change`
is `set`, `moved`, `removed` or `claimed` (an open list; a client keeps a value it does not know).
`lakana deploy --output json` prints the same names. A move of a model you may not read is left
out of the answer, as an adopted table you may not read is, and so is the warning about two
pointers on one version and, in a project version, the model's pointers (counted in
`hidden_pointer_models`). A deploy that moves nothing records
nothing.

**Reading them.** Everyone who may read the model may read its pointers and their history, in
the environment the pointers are set in:

| Command | What it shows |
|---|---|
| `lakana model pointer list gold.churn_model --env prod` | Each pointer that stands now, by name: the version it names, when the deploy that set it ran, its commit and who ran it. |
| `lakana model pointer show gold.churn_model champion --env prod` | One pointer, with the version it names: its format, whether loading it runs code, and its metrics. |
| `lakana model pointer history gold.churn_model champion --env prod` | Every move of one pointer, newest first: when, `change`, the version before and after, the commit and who. |
| `lakana model show` and `lakana model version list` | The pointers of a model, and those that name each version. |

A move is read back from the recorded periods: a pointer set where none stood is `set`, one that
named another version is `moved` (or `claimed`, on the same version), and one that a deploy,
rollback or undeploy took away is `removed`, with `to` empty; an undeploy's removal has no
commit. A pointer that does not stand answers 404 with code `model_pointer_not_found`:
``gold.churn_model has no pointer `challenger` in prod.``; its history answers the same only
when it never stood. A task token reads the versions and the commits, but not who deployed them
or the project version (both `null`).

A pointer belongs to the repository whose `lakana.yaml` holds it. When a model moves to another
repository and that repository names a pointer on the version it already stands on, the pointer
is `claimed`: it stays where it is, and from then on only the new repository moves or removes it.

A pointer is removed when the repository's `lakana.yaml` no longer names it, when its model leaves
the project, and when the repository is undeployed from the environment. `lakana undeploy` names
the pointers it removes, in its question and after it: by name those of models you may read, and
the others only as a count ("the pointers of 2 models you may not read"). It is refused if a
deploy or rollback changed the deployment while it asked. Once a pointer is removed, a scoring asset of
another repository that reads it by name fails until a deploy sets it again.

**Rolling back.** `lakana rollback` restores the pointers of the commit it rolls back to, as a
deploy of that commit would: from the pointers that commit's deploy recorded from its
`lakana.yaml`. The same checks apply, the moves are recorded and audited (with that commit), and
the rollback's answer and `lakana rollback` show them, so the pointers always match the deployed
commit. A pointer that can no longer be restored, because its version was deleted since or the
model is no longer trained there, or because you may not read the model, refuses the whole
rollback, and nothing moves:

``The rollback to 3f2a9c1e0b7d restores the model pointers of that commit's lakana.yaml, and one
of them cannot be restored, so nothing was rolled back. Deploy a commit whose pointers name live
versions of models this repository trains, or roll back to another version.``

followed by the pointer's own message. Pointers are never read from a manifest that a client
sends.

**A pointed version is kept.** A version a pointer names cannot be deleted by hand: ``Version 3 of
gold.churn_model is the `champion` in prod; move the pointer in lakana.yaml and deploy before
deleting it.`` (409, code `model_version_pointed`). The asset's `keep_versions` keeps the newest
versions **and** every version a pointer names, so a model can hold more live versions than
`keep_versions` says. Once a deploy moves the pointer away, the next run that stores a version
prunes it as usual.

## Scoring by pointer

A scoring asset reads the version a [pointer](#pointers) names with `"<model>@<pointer>"`, so the
same code scores with version 3 in `prod` and version 8 in `dev`, and a promotion needs no change
to the scoring project:

```python
@asset(
    inputs={
        "model": "gold.churn_model@champion",
        "rows": lakana.scoring_set(spine="silver.customers", model="model"),
    }
)
def churn_scores(model: lakana.Model, rows: pl.DataFrame) -> pl.DataFrame: ...
```

`"gold.churn_model@champion"` is short for `lakana.model_input("gold.churn_model",
act="champion")`. A pointer name is 1 to 32 lowercase letters, digits and underscores, starting
with a letter; `current` and `latest` are not pointer names.

**Which version a run reads.** The version the pointer named when the run was created. A deploy
that moves the pointer while the run is going changes nothing for it; the next run reads the new
version. The written table's lineage names the version read, and a scoring set joins the rows
to exactly that version's features. The run principal reads the version as it reads any
input.

**What the deploy checks.** The name must be a model the deploying principal may read
(``Input `<parameter>` reads pointer `<pointer>` of `<name>`, which is not a model, or you may not
read it; only a model has pointers: name a model, or ask for READ_TABLE on it.``). A pointer the
environment does not set is not refused, since the repository that trains the model may set it
later, and the deploy warns:

``gold.churn_scores: input `model` acts on pointer `champion` of `gold.churn_model`, which prod
does not set; its runs fail until the pointer is set under environments.prod.models.pointers in
the lakana.yaml of the repository that trains the model.``

A plain model input, which reads the latest version, deploys as before; when the environment
names a `champion` of that model, the deploy warns:

``gold.churn_scores: input `model` reads the latest version of `gold.churn_model`, but `prod`
names a champion; write "gold.churn_model@champion" to score with it.``

Each of these warnings names the asset it is about, and is shown only to the one who deployed and
to a reader who may read both the model and the asset.

**What fails at run time.** A pointer the environment did not set when the run was created fails the
task before it starts, with `upstream_missing`, and a pointer whose version was deleted since with
`code_changed` ([Loading a model](#loading-a-model)); neither is retried. A pointer can name a
version trained on a feature table the deploy never saw, so the task also checks, before it starts,
that the spine has that table's key columns (in any case), and fails for good with `code_changed`
otherwise ([Scoring sets](#scoring-sets), "At run time").

## Shadow scoring

A challenger is judged on the rows the champion scores, in the same run, before it is promoted.
`shadow=` names the pointers scored beside the one acted on:

```python
@asset(
    inputs={
        "model": lakana.model_input("gold.churn_model", act="champion", shadow=["challenger"]),
        "rows": lakana.scoring_set(spine="silver.customers", model="model"),
    },
    predictions=lakana.prediction_columns(),
)
def churn_scores(model: lakana.Model, rows: pl.DataFrame) -> pl.DataFrame:
    x = rows.select(model.feature_names).to_numpy()
    return rows.select("customer_id").with_columns(
        churn_score=pl.Series(model.model.predict_proba(x)[:, 1])
    )
```

The function is written for one model. Lakana calls it once per pointer, the acted-on one first,
each time with that pointer's version as `model` and the scoring set joined to that version's
features, so a challenger trained on other features still gets the right columns. The rows of
every call go to the asset's one table in one commit: a customer has a row from the champion and
a row from the challenger. The [prediction columns](#prediction-columns) tell them apart, and only
the champion's rows have `act` true. A downstream asset that acts on the scores reads `WHERE act`.
Each pointer's scoring set is read just before its call and let go after it, so a task holds one
scoring set at a time, beside the rows scored so far.

**Rules.**

- `shadow=` needs `act=`, names each pointer once and at most 15 pointers; `act=` and `version=`
  do not go together. `@asset` and the deploy refuse each with its own message.
- An asset that shadows must have `predictions=lakana.prediction_columns()` and keep its version,
  pointer and act columns (``input 'model' shadows challenger, so its rows need the columns
  that tell the pointers apart: add predictions=lakana.prediction_columns() and keep its version,
  pointer and act columns``).
- A `merge` or `history` write keys on the pointer column too, since the table holds a row per
  pointer: ``` `gold.churn_scores` merges on (customer_id) and holds a row per pointer; add
  "model_pointer" to key.``` (a `history` write says ``keeps the history of its rows on``).
  A `replace` or `append` write needs nothing more.
- Every call must return the same columns: ``the rows scored with pointer `challenger` do not
  have the columns of those scored with pointer `champion`: <difference>; return the same columns
  for every pointer`` (phase `validate`).
- A shadow pointer the environment does not set is warned about at the deploy
  (``gold.churn_scores: input `model` shadows pointer `challenger` of `gold.churn_model`, which
  prod does not set; its runs score without it until it is set.``), shown only to the one who
  deployed and to a reader who may read both the model and the asset. At run time it is left
  out: the task scores with the other pointers, and the worker's log says so.
- Two pointers on one version (as just after a promotion) load the version once and score it
  once per pointer.
- With [`lakana.batched`](python-assets.md#batches), the acted-on pointer's call goes through
  every batch, then each shadow pointer's call does; the table is written in one commit at the
  end, so a failed call writes nothing.

**What the deploy reads.** The run principal must be able to read the feature tables of every
version the pointers name, and the deploy grants the task exactly those tables. A deploy that
cannot read them all is refused: ``Scoring set `rows`: you may not read every feature table the
versions of `gold.churn_model` its pointers name were trained on; ask for READ_TABLE on the
tables of their training sets.``

**Lineage.** The write records an edge from the model per version that scored it, each with its
version number. The lineage graph (`lakana table lineage`) shows one edge per pair of tables, the
newest, so it names one of those versions.

## Prediction columns

`predictions=lakana.prediction_columns()` adds to every row the columns that say where it came
from. It is opt-in: without it Lakana adds nothing, and an asset that does not shadow does not
need it.

| Column | Type | What it holds |
|---|---|---|
| `model_version` | `int32` | The model version that scored the row. |
| `model_pointer` | `string` | The pointer the version was read by; `null` for a pinned or latest version. |
| `act` | `bool` | Whether the row is to be acted on: true for the `act=` pointer, a pin and the latest version; false for a shadow pointer. |
| `scored_at` | `timestamp[us, UTC]` | The run's time: the time it was scheduled for, else when it started; the same for every row of the run. |
| `ab_test` | `string` | Only with `split=`: the A/B test the run scored in ([Scoring in an A/B test](#scoring-in-an-ab-test)). |
| `ab_group` | `string` | Only with `split=`: the pointer whose group the row's entity is in. |

Each argument renames its column or, with `None`, leaves it out:
`lakana.prediction_columns(version="scored_by", scored_at=None)`. `model=` names the model input
the rows come from, needed only when the asset reads more than one model. These names and types
are a promise: they do not change without a major release.

The function returns its own columns; Lakana adds these after it returns. A column the function
returns with one of these names, in any case (`ACT` is `act` to a query), is refused (``the asset
returned a column `act`, and Lakana adds a column of that name for the model's act; rename the
asset's column, or Lakana's with lakana.prediction_columns(act=...)``, phase `validate`), and so is
one the asset declares as a measure or a reference, in any case, at the deploy. A frame with several
rows per spine row, such as a forecast, or with several prediction columns, such as quantiles, is
kept as it is: each row gets the columns.

A prediction table is the natural spine of an [outcome set](python-assets.md#outcome-sets):
`lakana.outcome_set(spine="gold.churn_scores", outcome="gold.fact_cancellations", within="30d")`
takes its time from `scored_at` and its key from the model input's `split=` columns when it has
them, and gives each prediction the outcome that followed it, `known` once the window has passed.

An outcome set can also give a model asset its labels: did the customer leave within 30 days of
each row? Train only on `known` rows. An `open` row is unlabelled, not a negative: its outcome
may still come. An outcome set joins only the outcome, with no point-in-time join of features;
take the features from a `lakana.training_set(...)` on the same spine, so that the model's
scoring sets know them ([Training sets](features.md#training-sets)). The outcome columns never
become features of a scoring set.

## A/B tests

An A/B test puts a share of your entities (customers, accounts, stores) in the group of one
pointer, the challenger, while every other entity stays with the pointer your scoring assets act
on. Both groups are scored by both versions, as in [shadow scoring](#shadow-scoring); only which
prediction is acted on follows the group. Comparing the outcomes of the two groups later says
whether acting on the challenger does better.

A scoring asset takes part when its model input names the entity's key with `split=`
([Scoring in an A/B test](#scoring-in-an-ab-test)); one that does not scores as it did.

**Starting a test** is a commit and a deploy of the repository that trains the model, beside its
[pointers](#pointers) and in one environment ([`models.ab_tests`](lakana-yaml.md#models)):

```yaml
environments:
  prod:
    models:
      pointers:
        gold.churn_model: {champion: 3, challenger: 5}
      ab_tests:
        gold.churn_model: {name: retention_jan, split: {challenger: 10%}}
```

A model has at most one test per environment, with one arm: the pointer under `split` and its
share, from `0.01%` to `50%`. Above half the challenger would act for most entities: that is a
promotion, so move the pointer instead. dev can run a test at 50 % while prod runs it at 10 %.

**Which group an entity is in** comes from its key alone, so an entity stays in its group across
runs, and the assignment can be repeated anywhere. The key's values are written as text (an
integer in decimal digits, a string as it is, a date as `YYYY-MM-DD`, a UUID in lower case with
hyphens) and joined, after `lakana-ab-1`, the model's name in lower case and the test's name, by
the character U+001F. The entity's bucket is the first 8 bytes of the SHA-256 of that text, read
as an unsigned big-endian number, modulo 10,000; the entity is in the arm when its bucket is
below the share in hundredths of a percent (1,000 for 10 %). The integer `42` and the string
`"42"` give the same text, and so the same group. A key value of another type, such as a float
or a timestamp, and a null key are refused. The test's name is part of the text but the
environment is not, so dev and prod put an entity in the same group. In DuckDB, the bucket of a
row of a table keyed by `customer_id` is:

`('0x' || substr(sha256('lakana-ab-1' || chr(31) || 'gold.churn_model' || chr(31) || 'retention_jan' || chr(31) || CAST("customer_id" AS VARCHAR)), 1, 16))::UBIGINT % 10000`

and the row is in `challenger`'s group when that is below 1000. The expression matches the
assignment only for integer, string, date and UUID key columns: DuckDB would also give a bucket
to a float, boolean or timestamp column, which Lakana refuses as a key. These bytes do not
change without a major release.

**Widening or narrowing** a test keeps its name and changes its share. The buckets below the
old share stay where they are, so widening from 10 % to 20 % keeps everyone already in the
challenger's group and adds about 10 % of the entities; narrowing moves only those above the new
share back. **A new name reshuffles**: it is a new test with new groups. **Ending** a test is
removing it from `lakana.yaml` and deploying; the prediction rows and the test's history stay.
Deploying the same name again **resumes** it, with the same groups. `lakana deploy` prints each
change with the share of entities it moves, for example
``A/B test `retention_jan` of `gold.churn_model`: challenger 10% → 20%; about 10% of entities
move from the act pointer to challenger.``, and the deploy's answer has them as
`ab_test_changes`: `{model, test, change, before, after, moved_share}`, where `change` is
`started`, `share_changed`, `ended` or `resumed` (an open list), `before` and `after` are the arms
as pointer → share in hundredths of a percent (`null` when no test stood, or when it ends) and
`moved_share` is the share of entities that changes group, in the same unit. A dry run lists the
same changes and records nothing; a deploy that changes nothing records nothing.

**What the deploy checks.** The test must be on a model a Python asset of the deployed
repository trains:

``A/B test `retention_jan` names `gold.churn_model`, which no asset of this repository trains;
start A/B tests in the repository that trains it.``

Its arm must be a pointer the same `lakana.yaml` sets in that environment:

``A/B test `retention_jan` of `gold.churn_model` has the arm `challenger`, which is not a
pointer of `gold.churn_model` in prod; set it under `environments.prod.models.pointers` in the
same lakana.yaml.``

While the test stands under its name, its arm keeps one version, and so does every other pointer
of the model, since any of them may be the one a scoring asset acts on. A deploy that moves or
removes one is refused:

``Pointer `challenger` of `gold.churn_model` is an arm of A/B test `retention_jan` in prod; end
the test or give it a new name in the same commit, so its results compare one version.``

(for another pointer: ``Pointer `champion` of `gold.churn_model` moves while A/B test
`retention_jan` runs in prod, and scoring assets may act on it; …``). This holds for every pointer
of the model, so not even a pointer nothing uses any more can be removed while the test runs:
remove it in the commit that ends or renames the test. Ending the test and moving the pointer in
one commit is allowed, and that is how a promotion after a test looks. Setting a new pointer is
not a move. For the same reason a test keeps its arm: another pointer as the arm under the same
name is refused:

``A/B test `retention_jan` of `gold.churn_model` keeps its name in prod but changes its arms
from `challenger` to `challenger2`; end the test or give it a new name in the same commit, so
its results compare one version per arm.`` An arm on the version another pointer names (as just after a
promotion) is recorded, and the deploy warns that the test compares that version with itself. The
deploy checks again while it records, under the model's lock, and records nothing of a deploy
that fails.

**What the deploy records.** Every start, change of share, end and resumption opens or closes a
period of the test: its name and share, the commit and the project version of the deploy, who
ran it, and when and by whom a later deploy, rollback or undeploy closed it. Each change is one
`MODEL_AB_TEST_CHANGED` audit event ([Audit events](#audit-events)). A test belongs to the
repository that started it: an undeploy of that repository ends its tests. `lakana undeploy`
says so in its question and after it, naming the tests of models you may read
(``gold.churn_model retention_jan (challenger 10%)``) and counting the others ("the A/B tests of
2 models you may not read"). An ended test keeps its history, and a deploy that names it again
resumes it with the same groups. A change of a model
you may not read is left out of a deploy's answer, and so is, in a project version, the model's
test (counted in `hidden_ab_test_models`). A refusal of a test, which names its model, is shown
in a failed deploy's error only to the one who deployed and to the model's readers.

**Rolling back.** `lakana rollback` restores the tests of the commit it rolls back to, as a deploy
of that commit would, under the same checks. A test that cannot be restored, such as one that
would stand on under its name while the rollback moves its model's pointers back, refuses the
whole rollback:

``The rollback to 3f2a9c1e0b7d restores the A/B tests of that commit's lakana.yaml, and one of
them cannot be restored, so nothing was rolled back. Deploy a commit that ends or renames the
test, or roll back to another version.``

followed by the test's own message. Tests are never read from a manifest that a client sends.

### Scoring in an A/B test

A scoring asset takes part in a test by naming, on its model input, the columns that key an
entity, beside the pointer it acts on and the columns Lakana adds:

```python
@asset(
    inputs={
        "model": lakana.model_input("gold.churn_model", act="champion", split=["customer_id"]),
        "rows": lakana.scoring_set(spine="silver.customers", model="model"),
    },
    predictions=lakana.prediction_columns(),
)
def churn_scores(model: lakana.Model, rows: pl.DataFrame) -> pl.DataFrame:
    x = rows.select(model.feature_names).to_numpy()
    return rows.select("customer_id").with_columns(
        churn_score=pl.Series(model.model.predict_proba(x)[:, 1])
    )
```

`split=` names one to four key columns and needs `act=`, the pointer that every entity outside
the test is acted on with. The function returns the key columns with its predictions, as it does
anyway to say which row is whose. A run reads the test that stood when the run was created, so
a deploy that starts, widens or ends a test while a run is under way changes the next run, never
half of one; when no test stands, the asset scores as it would without `split=`.

**Every row is scored by both versions**, as in [shadow scoring](#shadow-scoring): the act
pointer's and the arm's, whether or not the arm is among the asset's `shadow=` pointers. Only
`act` follows the group: for each entity it is true on the rows of the version of its group and
false on the others, so each entity has exactly one set of rows to act on, and a forecast with
several rows per entity keeps one group for all of them. The pointers the asset shadows besides
are never acted on. The group comes from the key as described above, so a SQL query over the
table can recompute it.

**Two more columns** say which test and group each row belongs to; they are added only to an
asset with `split=`, and only when `prediction_columns()` asks for them by name or by default
(`test=None` or `group=None` keeps the default name; there is no way to leave them out while the
asset splits):

| Column | Type | What it holds |
|---|---|---|
| `ab_test` | `string` | The name of the test that stood when the run was created; `null` when none stood. |
| `ab_group` | `string` | The pointer whose group the entity is in: the arm, or the act pointer; `null` when no test stood. |

Both columns are on every row, the shadow rows too, so a comparison can join outcomes to the
groups directly. They follow the rules of the other prediction columns: a column the function
returns under one of these names is refused, and they can be renamed
(`prediction_columns(test="experiment", group="arm")`).

**The deploy checks the asset** as it does a shadow: `split=` without `act=`, more than four
columns, a column named twice or a column Lakana adds are refused (``split= needs act=: name the
pointer the entities outside the A/B test are acted on with, such as act="champion"``), and so is
an asset with `split=` that does not keep its prediction columns (``input 'model' splits by
['customer_id'], so its rows need the columns that say which version scored them and whether to
act on them: add predictions=lakana.prediction_columns() and keep its version, pointer, act and
scored_at columns``). An asset that acts on a pointer of a model with a standing test, without
`split=`, is deployed with a warning that names the asset, one line per such asset:
``gold.churn_scores: input `model` acts on `champion` of `gold.churn_model`, where prod runs A/B
test `retention_jan`; add split=[<key columns>] to take part.`` It is shown to the one who
deployed, and to a reader of the run who may read both the model and the asset's table.

**At run time** the rows of every pointer must carry each key column, of an integer, string,
date or UUID type, without nulls; otherwise the run fails in phase `validate`, for example:

``The rows of pointer `challenger` have no column `customer_id`, which split= names; return the
key columns with the predictions.``

``Column `customer_id` of the rows of pointer `champion` is double; split= reads keys of
integers, strings, dates or UUIDs: cast the column, or split by another.``

A run whose arm is not set as a pointer in its environment fails before it scores (``gold.churn_model
has no pointer `challenger` in prod, which A/B test `retention_jan` scores its arm with; …``).
So does a run of an asset whose act pointer is itself an arm of the test, which leaves the
entities outside the test no other pointer to be acted on with; the test may have started after
the asset was deployed, so this is found at run time, with `code_changed`:

``gold.churn_scores acts on `challenger` of gold.churn_model, which is an arm of A/B test
`retention_jan` in prod, so the entities outside the test have no other pointer to be acted on
with; set act= on input 'model' to the pointer they are acted on with, such as act="champion",
or remove split=``

**Group sizes.** Each run that succeeds records, per group, how many distinct entities and how
many rows it acted on, with the test, the run and the table. A run whose checks fail, and whose
table is set back, records none. They are counts of the table's own act rows, so a query over
the table gives the same numbers; what an entity did afterwards is for your own outcome tables to
say ([Comparing versions](#comparing-versions)). To count each entity once, a run keeps the
distinct keys it acted on until it ends, also in batched mode. It holds up to a million of them
in memory. Past that, it writes them to disk, in a private directory inside the task's own
directory on the worker, spread over 64 files per group by their hash. A key acted on again
later (another batch, another horizon) may be written again, but a file is compacted to its
distinct keys whenever it holds more than twice as many lines, so the files take at most about
twice the distinct keys' size as text: some 50 MB per million distinct UUID keys, 15 MB per
million distinct integer keys, and up to twice that. The run counts them before it commits its
rows, one file at a time, so memory holds about a 64th of a group's distinct keys while it
counts. If the files cannot be written or read (a full disk, say), the attempt fails at phase
`upload` before anything is committed, names the error, and is tried again. The run removes the
files when it ends, and the worker removes the task's directory after a cancel or a crash as
well.

### Reading a model's A/B tests

Anyone who may read the model reads its tests, their history and their group sizes:

| Command | What it shows |
|---|---|
| `lakana model ab-test list gold.churn_model --env prod` | Each test, the newest started first: `running` or `ended`, its arms and shares, and when, by which commit and by whom it first started. `--status running` or `--status ended` lists only those. |
| `lakana model ab-test show gold.churn_model retention_jan --env prod` | One test, with the group sizes of its newest scoring run: per prediction table and arm, the distinct entities and the rows it acted on. |
| `lakana model ab-test history gold.churn_model retention_jan --env prod` | Every change, newest first: when, `change` (`started`, `share_changed`, `ended`, `resumed`), the arms before and after, the share of entities that changed group, the commit and who. |
| `lakana model ab-test run list gold.churn_model retention_jan --env prod` | The group sizes of every scoring run, newest recorded first: one line per run, prediction table and arm. |

`lakana model show` adds a line for the test that runs, such as
`A/B test: retention_jan runs, challenger 10%, first started 2026-12-07T12:00:00Z.`

A test is every period of one name on the model in the environment, so widening it or resuming
it keeps the test, and its start is the first deploy that started it. Shares are written in
hundredths of a percent in JSON (`{"challenger": 1000}` is 10 %), as in a deploy's answer.

**Group sizes follow the prediction tables.** The sizes of a run name its prediction table, so
you see them only for the tables you may read: the rest are left out, without their names, and
`hidden_tables` says how many there are. A test whose every table you may not read shows no
sizes (`sizes` is `null`). A task token sees no one who deployed and no run identifiers, as for
pointers.

A test that never ran on the model in the environment answers 404 with the code
`ab_test_not_found`:

``gold.churn_model has no A/B test `spring` in prod; `lakana model ab-test list gold.churn_model
--env prod` lists its tests.``

### Comparing the groups

A test is judged on what happened to the entities afterwards, which your own tables record: a
churn, an order, a repair. An [outcome set](python-assets.md#outcome-sets) joins that outcome to
the prediction table, and `lakana.compare_groups` compares the groups in an asset of yours, whose
table is the test's result:

```python
@asset(
    inputs={
        "rows": lakana.outcome_set(
            spine="gold.churn_scores",
            outcome="gold.fact_churn_outcome",
            within="30d",
            columns=["churned"],
        ),
    },
)
def churn_ab_result(rows: pl.DataFrame) -> pl.DataFrame:
    return lakana.compare_groups(
        rows.filter(pl.col("act")),
        outcome="outcome_churned",
        kind="proportion",
        unit="customer_id",
    )
```

`lakana.compare_groups(frame, *, outcome, kind, group="ab_group", control="champion",
unit=None, time="scored_at", by=(), state="outcome_state", level=0.95)` takes a
`pyarrow.Table` or a `polars.DataFrame` and returns the same type. `kind` is `"proportion"` for an
outcome of 0 and 1 (or false and true; any other value is refused, naming the values found) or
`"mean"` for any number. Give it the rows acted on (`act`): each entity has one set of them, while
every version scores every entity.

**Which rows count.** Only rows whose outcome is `known` are compared. A row whose state is
`missing` is counted in `missing`. A row that is `open` is counted in `open`, and so is a row of a
state this release does not know, since an outcome may still come and is not a "no".

**A known row without a value** (null or NaN) is what an outcome set gives when nothing happened in
the window. A table that records only the events, such as `gold.fact_cancellations` with one row
per cancellation, gives every customer who stayed a known row with a null value:

- **For a proportion** it counts as 0, "did not happen": a "no" is not missing. The rate is over
  every known row.
- **For a mean** there is no value to average, so it is counted in `missing`, and the mean is over
  the rows with a value. When no event means a value, such as "no purchase, no revenue", fill it
  first: `rows.with_columns(pl.col("outcome_amount").fill_null(0))`. Without filling, a mean covers
  only the customers who had an event, so the groups it compares are no longer the randomised
  ones.

With `state=None` every row is known. Rows without a group, scored while no test stood, take part
in nothing. With `unit=` (the entity's key, such as `"customer_id"`), each entity counts once, by its
earliest row by `time` (its first exposure to the test; ties go to the group first in order, then
to the earlier row), so a customer scored every day counts once. Without `unit=` every row counts,
and an entity scored many times makes the interval narrower than it should be. A key column with a
null is refused, and so is a null `time` with `unit=`. `by=` compares each value on its own, such
as each horizon of a forecast.

**What it returns.** One row per combination of `by` and group, the control first and then the
other groups in order:

| Column | Type | What it holds |
|---|---|---|
| the columns of `by`, and the group column | as given | The combination and the group. |
| `rows` | `int64` | The rows compared: every known row for a proportion, the known rows with a value for a mean. |
| `open` | `int64` | The rows whose outcome may still come. |
| `missing` | `int64` | The rows of state `missing`, and for a mean the known rows without a value. |
| `value` | `float64` | The rate of 1 for a proportion, the mean for a mean; null without a compared row. |
| `difference` | `float64` | The group's value minus the control's; null on the control's row. |
| `lower`, `upper` | `float64` | The interval of the difference at `level`; null on the control's row and when `state` is `too_few`. |
| `relative` | `float64` | The difference over the control's value; null when that is 0, and on the control's row. |
| `state` | `string` | `ok`, or `too_few` when the group or the control has fewer than 30 compared rows, for a proportion fewer than 5 rows of either outcome, and for a mean when both groups hold a single value each (with no spread, the interval would have no width). An open list. |

The interval of a proportion is Newcombe's hybrid score interval (from the Wilson score interval
of each group); of a mean, Welch's, with the normal quantile, which makes it slightly narrower than
the t interval for small groups (about 4 % at 30 rows). `level` lies above 0.5 and at most at
0.999. There are no p-values and no verdict: the result shows how large the difference may be,
and a person decides. Decide how long the test runs before it starts: looking at the result every
day and stopping at the first interval that excludes zero makes a false "win" far more likely than
`level` says.

The function, its parameters and its columns are a promise: none is renamed or removed without a
major release. The errors are in the [SDK reference](sdk/ab-compare.md); a test from start to
end: [Run an A/B test](../how-to/train-and-score-a-model.md#run-an-ab-test).

## Comparing versions

Lakana gives the comparison; a person decides on a promotion. The comparison is data in your own
tables: the metrics a training asset logs are rows of `<model>__metrics`
([Params and metrics in SQL](#params-and-metrics-in-sql)), and a comparison asset writes the
metrics of the rows a champion and a challenger scored to a table. Two functions of the SDK
compute the usual metrics, with pyarrow alone and no model library:

| Function | Returns |
|---|---|
| `lakana.evaluate(label, prediction, *, task, threshold=0.5)` | A `dict` of metric name to value, for `lakana.log_metrics`. `label` and `prediction` are pyarrow arrays, polars Series or anything `pyarrow.array` takes. |
| `lakana.compare(frame, *, label, prediction, task, by="model_version", threshold=0.5)` | The same metrics per group, as a long frame of the type given (a `pyarrow.Table` or a `polars.DataFrame`). `prediction` may name several columns, such as a forecast's quantiles, and `by` any columns, such as `["model_version", "model_pointer"]`. |

**Metrics.** `task` is `"classification"` or `"regression"`. Both are open lists: a later release
may add tasks (such as quantile or multi-class), and a task the SDK does not know is refused,
naming the two; it may also add metrics to a task, so adding one is additive, and code that reads
`evaluate`'s dict or the comparison table keeps a metric it does not know.

| Task | Metric | What it is |
|---|---|---|
| `classification` | `auc` | Area under the ROC curve; a tie counts as half. |
| | `log_loss` | Mean negative log-likelihood, each probability clipped to the float's epsilon from 0 and 1. |
| | `brier` | Mean squared difference of probability and label. |
| | `accuracy` | Share of rows called right, a row being called positive when its prediction is at least `threshold`. |
| | `precision` | Of the rows called positive, the share that are. |
| | `recall` | Of the positive rows, the share called positive. |
| | `f1` | The harmonic mean of precision and recall. |
| | `positive_rate` | Share of rows called positive. |
| `regression` | `mae` | Mean absolute error. |
| | `rmse` | Root of the mean squared error. |
| | `r2` | Coefficient of determination: one minus the squared error over the label's variance. |
| | `bias` | Mean of prediction minus label: positive when the model guesses high. |

A classification is binary: the label holds 0 and 1 (as integers, floats or decimals, such as the
`DECIMAL` DuckDB gives `CASE WHEN ... THEN 1.0 ELSE 0.0 END`), or false and true; any other value
is refused, naming the values found. The prediction is the probability (or a score) of the positive
class.

**What is left out.** A row whose label or prediction is null or NaN is left out, and `compare`
counts the rows used in `rows`. A metric that is undefined for the rows given is left out, never
`NaN`: `auc` of a label with one class, `precision` when no row is called positive, `recall` with
no positive label, `f1` with neither, `log_loss` and `brier` when a prediction lies outside 0 and
1, `r2` of a constant label, and every metric when no row is left. An infinite value is refused.

**What `compare` returns.** The columns of `by`, with their types, then `prediction` (the
prediction column's name, text), `metric` (text), `value` (a float) and `rows` (an integer). Groups
come in the order of their values, nulls last (a latest-version row has no `model_pointer`); within
a group, the prediction columns in the order given and the metrics in the order of the table
above. A dictionary column of `by`, such as a polars `Categorical` or `Enum`, is grouped by its
values and returned as them. A column of `by` named `prediction`, `metric`, `value` or `rows`, and
a column named twice, are refused.

The function names, the task names, the metric names and the columns of `compare` are a promise:
none is renamed or removed without a major release. The parameters and errors are in the
[SDK reference](sdk/evaluation.md); a comparison asset that writes the table, and the promotion
after it: [Promote a challenger](../how-to/train-and-score-a-model.md#promote-a-challenger).

### Finding the comparison tables

Lakana finds the tables `lakana.compare` and `lakana.compare_groups` wrote by lineage and by their
columns, without a mark of its own: it walks the declared lineage downstream of the model, at most
two hops (the prediction table, then the asset that compares it), and keeps each table whose
columns hold every column one of the two functions writes. A table with all of
`compare_groups`'s columns is a `groups` table; one with all of `compare`'s is a `metrics` table.
`by` is the table's other columns, in its schema order: the columns it compares by, such as
`model_pointer`, or the group column, such as `ab_group`. Renaming or dropping one of the
promised columns hides the table from the list; adding columns does not.

The walk is yours: a table you may not read is not listed, and neither is a comparison downstream
of a prediction table you may not read. Lakana looks at the first 50 tables it reaches, nearest
first; when there were more, `truncated` is `true`, and a comparison further away may be missing.
The tables are listed by `GET …/models/{name}/comparisons`, `client.models.comparisons`,
`lakana model compare` and the Compare page of the web interface, which reads their rows as you,
with your masks and row filters ([Look at a model](../how-to/look-at-a-model.md#5-compare-versions)).

### Comparing versions from the command line

`lakana model compare` puts versions of one model side by side: a column per version, headed by
its number and the pointers that name it (`version 2 (champion)`), and a row per metric its
training logged, with an empty cell where a version has no such metric. Each version is one
training run, with its own run, commit and metrics. Without version numbers it compares the
versions `champion` and `challenger` name. When those are fewer than two distinct versions (one
pointer stands, both name the same version, or neither stands), it adds the newest live versions
beside them up to two, in ascending order; a model with one live version is shown alone, with a
line that says so and how many versions were deleted. A pointer that names a deleted version
shows it, marked `deleted`; when no live version stands beside it, the line says the model has no
live version and counts that one among the deleted. Name up to 10 versions to compare them in
the order given. Below the table it lists the
comparison tables found downstream of the model, as above, each with the `lakana table preview`
command that shows its rows:

<!-- source: docs/examples/model-registry/run.sh#model-compare -->
```bash
lakana model compare gold.churn_model --env dev
```

A reader who may not read the model is refused (exit 5) with the same words whether it exists or
not, and a table the reader may not read is not listed. `--output json` prints one object:
`versions` (each as `lakana model version show` prints it), `comparisons` (each with `table`,
`kind`, `by` and `columns`) and `comparisons_truncated`. When the comparison tables cannot be
listed, for example while the server's lineage graph is busy, the versions are still printed
(`comparisons` and `comparisons_truncated` are `null` in JSON), then the error, and the command
exits with the error's code. The whole example, with its output:
[Score it in shadow](../how-to/train-and-score-a-model.md#score-it-in-shadow). The options are in the
[CLI reference](cli/lakana-model.md#lakana-model-compare).

## Drift

A model learns what its training data held. When the rows it scores stop looking like that data,
or its predictions stop looking like its usual ones, its scores may no longer mean what they did.
Lakana watches both, with the measure of [table drift](table-health.md#drift): the population
stability index (PSI) of each column, which fires from 0.2, or a null rate that moved by 10
percentage points or more.

**The training profile.** When a model asset stores a version, the version's commit queues a
profile of each training set with it, so a worker that stops or dies after the commit loses
none. The worker that ran the task, or the workers' sweep, reads each training set again, as the
run's principal and at the snapshots the training reads recorded, and stores a profile of the
version's features: for each, its rows and nulls and, as for a table, its
percentiles or its most common values. The profile is frozen with the version and kept as long as
its record. It comes from Lakana's own read of the data, never from the task: a model record that
carries a profile is refused like any field it does not have. A version trained from several
training sets is judged against the largest. A training profile that fails 3 times leaves the
version as usable as before; its scoring runs then say `no_metrics` with reason
`no_training_profile`, as do those of a version stored before this release.

An [external table](../how-to/register-files-as-an-external-table.md) has no snapshots to pin, so
a training or scoring profile reads it as its files are when the profile runs, not as the task
read them.

**Feature drift.** After a scoring run succeeds, the worker reads each [scoring
set](#scoring-sets) again for every version the run scored (a [shadow](#shadow-scoring) pointer's
too), as the run's principal and at the snapshots the task's own read of it recorded, and
compares each feature with that version's training profile. The run's success and these profiles
are recorded together. It is on for every scoring set;
`lakana.scoring_set(spine=..., model=..., drift=False)` switches it off for one. A scoring set the
task never read (it did not take its parameter) gives `no_metrics` with reason `not_read`.

**Prediction drift.** An asset that adds [prediction columns](#prediction-columns) opts in with
`drift=` on its predictions, and each version's predictions are then compared with that version's
usual ones:

```python
import polars as pl

import lakana
from lakana import asset


@asset(
    inputs={
        "model": "gold.churn_model",
        "rows": lakana.scoring_set(spine="silver.customers", model="model"),
    },
    predictions=lakana.prediction_columns(),
    drift={"columns": ["churn_score"]},
)
def churn_scores(model: lakana.Model, rows: pl.DataFrame) -> pl.DataFrame:
    """Each customer's chance to stop ordering, watched for drift."""
    x = rows.select(model.feature_names).to_numpy()
    return rows.select("customer_id").with_columns(
        churn_score=pl.Series(model.model.predict_proba(x)[:, 1]),
    )
```

| Key | Default | Meaning |
|---|---|---|
| `columns` | required | The prediction columns to watch, or `all` for every column the asset returns. A column Lakana adds is refused. |
| `reference` | the version's first run | What a run is compared with: leave it out for each version's first run in the environment, or `previous` for its run before. A time is refused. |
| `threshold` | `0.2` | The PSI from which a column fires, from 0.05 to 2.0. |
| `by` | none | At most 2 columns that split the rows into segments, such as `["horizon"]` for a forecast; each segment is compared with the same segment of the reference. At most 100 segments per run: more give `no_metrics` with reason `too_many_segments`. |

The rows of a run are those whose `scored_at` is the run's time, so an append table that keeps
earlier runs is read for this run alone, at the snapshot its write made. A resumed run shares the
scheduled time of the run it resumes, so rows that run had already appended count too. They are grouped by
`model_version`: the champion's and a challenger's are judged each against its own. Each scoring
asset is compared with its own earlier runs, so two assets that score one version never mix. A
version's first run gives `no_history`; a version that keeps scoring unusually from its first run keeps that
as its usual until a new version is trained. Rows of a version number that has no model record are
left out. A failed prediction profile with `columns: all` records no result, as its columns are
not known; the failure shows only in the worker's log.

**Columns a policy restricts.** A feature of a table on which a row filter or column mask applied
to the training reads, or applies to the profile's read, is profiled as counts and nulls only: no
value of it is stored, and it is judged on its null rate alone. The rule is per table, so a mask
on one column counts the table's other features too. A feature of a view counts as coming from
every table behind the view, so a policy on any of them counts it only; so does a feature whose
view cannot be resolved. A prediction table that a policy restricts
for the run's principal is profiled the same way.

**Results.** Each judgement is one result per version, run, scoring asset, scoring set (for a
feature), kind (`feature` or `prediction`), column and segment, which names the version, the
pointer the run read it by, the run, the scoring asset's table (or, for an asset that writes an
artifact, its artifact), the scoring set, and the snapshots the data was read at. Each scoring
asset's results are its own: two assets that score one version through scoring sets of the same
name never share a firing. An asset whose table or artifact was dropped before its results are
judged is not judged, and the worker's log says so. Its states are those of table drift:

| State | When | `observed.reason` |
|---|---|---|
| `ok` | The column is within `threshold`, and its null rate moved less than 10 points. | |
| `fired` | It is not. | |
| `no_history` | A version's first run of its predictions in a segment, or a column its reference does not have. | |
| `no_metrics` | Nothing can be said. | `too_few_rows`, `retyped`, `not_finite` (as for a table); `no_training_profile`, `not_read`, `too_many_segments`; `error` (the profile failed 3 times) or `unreadable` (it ran out of its 2 minutes) |

The worker that ran the task profiles right after it, and the workers' sweep takes what is left. A
profile never fails the run. A profile that fails for good always finishes: if even its
`no_metrics` results cannot be written, it ends failed with no results, and the worker logs the
error once. The run may end before its profiles are judged: its `drift_due`
counts the ones the worker is still on, and `lakana run` and `client.runs.wait` return once it is
0, so a `lakana model drift list` after them lists the run's results. What a worker left to the
sweep (a failed attempt, a stopped worker, more than 10 profiles of one task) is not waited for. Results, scoring profiles and prediction profiles are kept for
`LAKANA_HEALTH__RETENTION_DAYS` (90 days by default), but each version's first and newest
prediction profile of each scoring asset and segment, which later runs are compared with.

**Reading drift.** `lakana model drift list` lists a model's results for the last 30 days unless
`--days` says otherwise (1 to `LAKANA_HEALTH__RETENTION_DAYS`); `--version`, `--kind`, `--column`,
`--state` and `--run` narrow it, as in `lakana model drift list gold.churn_model --env prod --state
fired`. A scoring run judges its results in steps, each scoring set and version and then the
predictions, each step at its own time; the list shows the newest step first and the results of one
step by version, kind and column. Each line gives the state, the version and its pointer, the kind,
the column and segment, the measure's value (`PSI 3.69` or `null rate 12.0 %`, or the reason of a
`no_metrics` result) and, for a fired result, the alert. `--output json` prints the page, each
result with `observed` and `band` (the new and the usual values), `measure`, `alert`, the scoring
asset's `table`, the `scoring_set`, the `snapshots` it read, `run_id` and `observed_at`. `lakana
model version show` sums up the version's newest scoring run in a `drift` line: its worst state, how
many columns fired, the run and when, or `no drift results`: it was not scored, no scoring run
judged anything for drift, or the results are past their retention.

**Drift in the models list.** `lakana model list` (`GET /environments/{env}/models`,
`client.models.list`) shows, for each model, when it was last trained and how it drifts, so you
can see which model in production needs a look without opening each one:

| Field | Column | What it says |
|---|---|---|
| `trained_at` | `trained` | When the current version was stored; `null` while the model has no live version. |
| `drift` | `drift` | Of the versions the model's pointers name, the newest scoring run that most needs a look: `fired` before `no_metrics`, `no_history`, a state this server does not know and `ok`; a tie goes to the newer run, and between runs judged at the same moment to the higher version. With no pointer standing, the current version's newest run. `null` (an empty column) when none of those versions has drift results. |

`drift` has the fields of a version's own `drift` (`state`, `fired`, `checked_at`, `run_id`) and
`version`, the version that run scored; the column prints them as `fired v7`. A version's own
`drift` carries `version` too. `state` is an open list: keep a value you do not know. A state a
newer worker sends that this server does not know ranks just above `ok`, in a run's own summary
as among versions, so it is shown rather than hidden behind `ok`. A
deleted version is never summed up. A task token sees no `run_id`, as everywhere.

`--search TEXT` (`?q=`, `q=` in the SDK) lists only the models whose dotted name
(`gold.churn_model`) contains TEXT, in any letter case, at most 255 characters; send the same
`q` with every page.

`lakana model profile show` prints a version's training profile (the current version's unless
`--version` names one): each training set with its rows, and each feature with its kind, rows,
share of nulls and values, or `counts only`. Its `state` is `ready` once a training set is
profiled and none is still due, `due` while one is, `failed` when every one failed, and `none` for
a version stored before training profiles were kept.

Whoever may read the model sees every result and the training profile with their values: a value
a policy restricted for the training or scoring read was never stored. As in a version's record,
a table you may not read is not named: the scoring asset's `table` is then `null`, and its
snapshot is left out of `snapshots`. Only the name is hidden: a `prediction` result's `observed`,
`band` and `segment` still summarise that table's rows. A task token sees no `run_id` and no
`alert`, which names the run, and may not filter by `run_id` (403).

**Messages.** A fired result is sent as the event `drift` to the `notify:` of every job whose
selection holds the scoring asset ([Get told when a job fails](../how-to/get-told-when-a-job-fails.md#when-a-message-is-sent)),
once: a column of a scoring asset's scoring set that keeps drifting sends one message until a run
in which it did not. A drift message belongs to no run, so a run's list of notifications does not
show it; it names the run. The alert names the version, the pointer, the column and its values:

> gold.churn_model version 3 (champion): feature tenure_days drifted from its training data: median 600, at training 60; middle 80 % 200–1,000, at training 20–100 (PSI 8.28, alerts from 0.20; run 8cc95c0e-7402-4015-9757-c07aec0153bc, 10 Dec 12:00 UTC); check what fills tenure_days upstream, or train a new version on recent data and move the pointer to it

It names no value, and no segment, for a version trained on a table a policy restricted and for a
column profiled as counts only; then the segments of one column send one message.

**The deploy refuses:**

| Text | Cause |
|---|---|
| ``drift: compares each run's predictions per model version, so it needs the version column of lakana.prediction_columns(...); keep it there (do not set it to None), or remove drift:`` | `prediction_columns(version=None)` or `scored_at=None` with `drift=`. |
| ``drift: columns: names model_version, a column Lakana adds to the predictions; name the predictions the asset returns`` | A column of `columns` or `by` that Lakana adds. |
| ``drift: reference: on predictions takes previous, or leave it out to compare each model version with its first run; not 2026-11-01T00:00:00Z`` | A reference time on predictions. |
| ``drift: by: splits a model's predictions into segments and needs predictions=lakana.prediction_columns(...) on the asset; remove by:`` | `by` on an asset without prediction columns. |
| ``drift= must be True or False: False stops comparing the scoring set with the model's training data`` | `scoring_set(drift=...)` that is not a boolean. |

## What a version records

Every field is written when the version is stored and never changes afterwards.

| Field | What it says |
|---|---|
| `format` | How the file is stored: `skops` (scikit-learn), `skops-arrow` (statsforecast and sktime: skops, with the pandas data as Arrow), `lightgbm` (LightGBM's text format), `xgboost` (XGBoost's JSON) or `pickle`. |
| `runs_code` | Whether loading the file runs code that the file carries. `true` exactly for `pickle`. Lakana sets it from the format; nothing a run sends changes it. |
| `library`, `library_version` | The library that made the model and its version, for example `scikit-learn` and `1.5.2`; `null` when not known. |
| `model_class` | The model's class, for example `sklearn.pipeline.Pipeline`. For `xgboost` it is one of `xgboost.Booster`, `xgboost.XGBClassifier`, `xgboost.XGBRegressor` and `xgboost.XGBRanker`. |
| `features` | The columns the model takes, in order, each with its `name` and its `type` in the training data (`null` when not known). At most 2,000. |
| `training_sets` | Each training set the model learned from: the function `parameter`, the `spine` table and its `time` column, and its feature `tables`, each with its `key`, its `time` column and the `columns` taken. |
| `inputs` | Each input of the asset that trained it: the `parameter`, the input's `name` (a table, an artifact, or a training, scoring or outcome set's spine), its `kind` (`table`, `artifact`, `model`, `training_set`, `scoring_set` or `outcome_set`), the `snapshots` its reads saw and, for an artifact, the `version` read. |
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
  ``` `gold.churn_model` is a model: a run of the asset that trains it stores its versions, with their training record. To store a file by hand, use another artifact name.```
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
and time column, that the deployed project version records for it, and the columns the read took:
those the training set names, in that order, or for a feature table taken whole every column but
its key and time that the table had at the snapshot the run's read saw. A column added to the
table after the read does not count, so a table that grows during a long training is no reason
to refuse the version.
The refusals:

| Refusal | When |
|---|---|
| `Query run <id> is not a read of this task attempt; a model records only what its own task read.` | A query run that does not exist, failed, wrote, or was submitted by another attempt or by a person. |
| ``Parameter `<name>` is not an input or a training set the deployed asset declares; a model records only the reads of its own inputs.`` | The record names reads of a parameter the asset does not declare. |
| ``Query run <id> read <table>, which input `<parameter>` does not read; record each read under the input it read.`` | A read is recorded under an input whose tables it did not read. |
| ``Training set `<parameter>` names other tables than the deployed project version records for it; deploy again and rerun.`` | The spine, the time column, the feature tables, or a feature table's key or time column differ from the deployed ones. |
| ``Training set `<parameter>`: feature table `<table>` gave its read other columns than the record names for it; a model records the columns its training read took.`` | A feature table's columns differ, in names or order, from those the training set names, or for a table taken whole from those it had at the read's snapshot. |
| ``Training set `<parameter>`: feature table `<table>` got new columns after this task started, and the record does not name them; run the asset again.`` | 409. The only difference is that a table taken whole has columns the record does not name: the columns are named when the task is prepared, before its Python environment is built and the other inputs are read. The harness retries the task, which names them anew. |
| ``Training set `<parameter>`: the columns feature table `<table>` had when this task read it cannot be found (its snapshot is gone, or no read of this task saw it); run the asset again.`` | 409. The snapshot the read saw has been expired since, no read of the run saw the table, or the run may no longer read it. The harness retries the task. |
| ``The columns of feature table `<table>` could not be read (storage error); run the asset again.`` | 503. The table's metadata could not be read; the harness retries the task. |
| ``Task '<asset>' trains a model and stores its versions with their training record; this task's lakana package is older than the server. Lock the project with the lakana of the server's release and deploy again.`` | A model task used the plain artifact commit. |
| `format must be one of skops, skops-arrow, lightgbm, xgboost or pickle, not <value>.` | An unknown format. |
| `model_class <value> is not one Lakana restores for format xgboost; it restores xgboost.Booster, xgboost.XGBClassifier, xgboost.XGBRegressor and xgboost.XGBRanker.` | An XGBoost class outside that list. |
| `The version records <count> <what>; at most <limit> can be stored with one version.` | Too many params, metrics, features, training sets, feature tables, key columns (32) or columns (2,000) of a feature table, or reads. |
| `<param or metric> name <name> must be 1 to 128 letters, digits or _ . : / -, starting with a letter, digit or _.` | A name outside the pattern. |
| `Training set <parameter> names feature table <table> twice; name each feature table once.` | A feature table listed twice in one training set. |
| `metric <name> is <value>; a metric must be a finite number.` | A metric that is `nan`, infinite, a text or true/false. |
| `param <name> must be a text of at most 1000 characters, a whole number, a finite number or true/false.` | A param value outside those. |

Each refusal carries a stable `code` in the error body beside the message
([Error codes](#error-codes)): `model_read_not_yours`, `model_read_not_an_input`,
`model_read_outside_input`, `model_training_set_changed`, `model_feature_columns`,
`model_feature_columns_added`, `model_feature_columns_unknown`, `model_needs_record`, and `model_record_invalid` for every
refusal of the record's own fields (format, class, names, counts, values). The column-read
failure is `storage_unavailable`.

A refused commit stores nothing, and the upload stays open, so a corrected commit can still use it.
A commit that is repeated after its answer was lost returns the version the first one stored.

## Params and metrics in SQL

Every version's params and metrics are also rows of two tables in the model's namespace, so you
compare runs with SQL, and grant, filter, audit and trace them like any table:

| Table | One row per | Columns |
|---|---|---|
| `<model>__params` (`gold.churn_model__params`) | param of a version | `version` (integer), `run_id`, `commit_sha`, `name`, `value` (the value as text: `true`/`false` for a boolean), `number` (the value as a number; `null` for a text or a boolean), `recorded_at` (when the version was stored, UTC) |
| `<model>__metrics` (`gold.churn_model__metrics`) | metric of a version | `version`, `run_id`, `commit_sha`, `name`, `value` (a number), `recorded_at` |

To follow one metric across versions, for example:
`SELECT version, value FROM gold.churn_model__metrics WHERE name = 'auc' ORDER BY version`.

**Who writes them.** Only Lakana, when a run of the model's asset stores a version: right after
the version, as that run's task, one append per table with the version's rows, and one lineage
edge from the model at that version to the table. A table that does not exist yet is created
with its first rows (or empty, for a version with no params). The deploy declares both names as
the model's: they are defined by the model's file, only git drops them, and an asset, another
repository's asset, or an existing table, view or artifact with either name is refused at deploy
(``` `gold.churn_model__params` holds the params of the model `gold.churn_model` and is written by Lakana; rename the asset that declares `gold.churn_model__params`, or the model.```,
or ``` `gold.churn_model__params` already exists in dev as a view, and Lakana writes the params of the model `gold.churn_model` there; drop it first, or rename the model.```).
A table that this model's own tracking write created (it carries the model's mark, which no
client can set) or wrote to (a version records it) is its own and deploys again; any other table
under either name is refused, and a tracking write never records or appends to one. To a deployer
who may not read that object the deploy says only
``` `gold.churn_model__params` is taken in dev, and Lakana writes the params of the model `gold.churn_model` there; rename the model, or ask whoever may read `gold.churn_model__params` to drop it.```
Once a version of the model has written the tables, a deploy tells from the database that they are the
model's, so it passes while storage is down. Before that it reads the table's files, and fails when
it cannot. Whoever may read the table is told why:

- `The storage of environment 'dev' could not be reached, so no table was read.` Deploy again in a
  moment.
- `The storage of environment 'dev' refused access, so no table was read.` The operator checks the
  storage credentials.
- `The storage credentials of environment 'dev' could not be loaded, ...` The secret they come from
  is missing or revoked; the operator sets it again.
- ``` `gold.churn_model__params` exists in dev, but its metadata cannot be read, ...``` The table's
  files are missing or broken; the operator checks them.

Anyone else is told that the name is taken, as above, or, when the storage could not be read at all,
``` `gold.churn_model__params` could not be checked, because the storage of dev could not be read. Deploy again in a moment; if it keeps failing, tell the operator.```

Two commits of one version that write at the same time append its rows once. When
the model leaves the
project, the two tables are [orphans](cli/commands.md#lakana-orphans) like any table git no longer
builds.

Nobody else writes them: not a person, not another task, not the model's own task through the
table routes, and not a break-glass write in a protected environment. Every such write, and a
drop, a rename away from either name, an Iceberg commit or a SQL write while the model is
deployed, is refused and audited as `PROTECTED_WRITE_DENIED` with `reason: model_tracking`. A
create or a rename onto either name is refused as for any name a deployed project declares
(``` `gold.churn_model__metrics` is declared by a deployed project. ...```). The
`TABLE_WRITE` of Lakana's own append carries `reason: model_tracking` and the attempt's
`task_run_id`. The refusal:
`` `gold.churn_model__metrics` holds the metrics of the model `gold.churn_model` and is written only by Lakana, when a run of the asset that trains the model stores a version. Log metrics in that asset (lakana.log_metrics) and run it again.``
Reading them, granting on them, row filters, column masks and maintenance are unchanged.

**Who reads them.** Whoever may read the table, as for any table. A grant on the model's
namespace covers the model and both tables; a grant on the model alone (`READ_TABLE` on
`gold.churn_model`) covers neither table, so grant the tables too, or the namespace. The run
principal of the model's asset needs `CREATE_TABLE` and `WRITE_TABLE` on the two tables, which a
role on the namespace or the environment gives.

**`tracked`.** A version says whether its rows are in both tables (`tracked`, in the REST answer
and `ModelVersion.tracked`): `true` once written and `false` while not. (`null` appears only for a
version a development build stored before this was added; no release stores one.)

Before the version is stored, the commit checks what the write will check: that the run principal
may create each table (`CREATE_TABLE`, while it does not exist) or write it (`WRITE_TABLE`), and
that a table under either name is the model's own. If not, nothing is stored and the task fails
once at phase `upload`, not retried, with the refusal (403, code `model_tracking_not_granted`):
``The run principal lacks CREATE_TABLE or WRITE_TABLE on `gold.churn_model__params`, where Lakana writes the params of the model `gold.churn_model`, so no version was stored. Give the run principal CREATE_TABLE and WRITE_TABLE on the model's namespace (a role on the namespace or the environment does), then run the asset again.``
or, for a table under either name that the model did not create (422, code `model_tracking_not_own`):
`<table> holds a table that the model <model> did not create; its params and metrics are not written there. Drop or rename that table, then run the asset again.`
So give the run principal those rights (a role on the namespace or the environment) before the model's first
run.

The version is stored first, then the rows are written. When the write itself is refused (the
environment was locked down, a grant revoked after the check, or the attempt superseded or
cancelled), the version stays stored and untracked, and the commit answers 403 with code
`model_tracking_refused`, so the task fails once, not retried:
``Version <n> of the model `<model>` is stored, but its params and metrics were not written to their tables: <refusal> The version stays stored and untracked, and this attempt is not retried; delete the version by hand if you do not want it.``
A repeated commit of an upload that already stored its version (the SDK resends it when an answer
is lost) is not checked again before it: a write refused then answers the same way.
When the write fails for another reason (storage fails, another writer won three times, any other
error), the version is stored all the same and says `tracked: false`, and the server's log says
why. The task harness then sends the same commit once more, which writes what is missing and
nothing twice; if the version is still not tracked, the task fails at phase `upload`:
`version <n> of <model> is stored, but the server could not write its params and metrics to the tables <model>__params and <model>__metrics, also when asked again; another attempt stores a new version. The server's log says why`.
What stays in either case: the failed attempt's version is live, and is the model's current
version for a scoring asset until a later one is stored. The last kind of failure is retried like
any failure that another attempt may not meet again, and each retry stores another version (with
its own record, and under `keep_versions` pushing older ones out); delete the untracked versions
by hand if you do not want them.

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
  `null`), as for an artifact, and of a pointer not who deployed it nor its project version.
- **A model's pointers are shown with the model.** They and their history are read with
  `READ_TABLE` on the model, like its versions; a model you may not read is not listed, so
  neither are its pointers.
- **The models list sums up drift without naming a table.** A model's `drift` and `trained_at`
  say no more than its versions' own pages do to the same reader: a state, a count, a time, the
  run and the version, never the table a scoring wrote. `q` filters only the models you may
  read, so a search never tells you that a model you may not read exists.

A model a reader may not read answers 403 with the same text as a model that does not exist. An
artifact that is not a model answers 404:
`models.notes is an artifact, not a model; see lakana artifact versions list.`

## What deleting keeps

A model version is deleted like an artifact version: by hand with `lakana artifact versions
delete`, or by the asset's `keep_versions` when a run stores a new one. The file goes, and the
record stays: what the model learned from and how it scored is history that later versions are
compared against. A deleted version still appears in the version list with its `deleted_at`, and
its record can be read, but its file can no longer be downloaded. Its rows in
`<model>__params` and `<model>__metrics` stay too: nothing deletes them with a version. Dropping
the model removes its records with it; the two tables stay until they are dropped as orphans.

A version a [pointer](#pointers) names is neither deleted by hand nor pruned by `keep_versions`
until a deploy moves the pointer away. Dropping the model removes its pointers and their history
with it; the `MODEL_POINTER_MOVED` events in the audit log stay.

## Error codes

Every error answer of the model routes carries a `code`, a stable name in lower snake case that a
program tells refusals apart by, beside `detail` (the message) and `type`; the CLI's `--output
json` error shows it too, and the SDK's exceptions have it as `code`. The model's own codes:

| Code | Status | When |
|---|---|---|
| `model_commit_task_only` | 403 | The model commit was sent by anyone but the run of the asset that trains the model. |
| `model_tracking_not_granted` | 403 | The run principal may not create or write the model's [params and metrics tables](#params-and-metrics-in-sql); no version is stored. |
| `model_tracking_not_own` | 422 | A table under the name of the model's params or metrics is not the model's; no version is stored. |
| `model_tracking_refused` | 403 | The write of the version's params and metrics was refused after the version was stored: the version stays stored and untracked. |
| `is_a_model` | 409 | An artifact upload or commit to a model's name, by someone who may read it. Someone who may not gets `conflict`, so the answer does not say that the name is a model. |
| `model_needs_record` | 422 | A model task used the plain artifact commit. |
| `not_a_model` | 404 | The name is an artifact that is not a model. |
| `no_model_version_yet` | 404 | `current` of a model that has no version yet. |
| `model_version_without_record` | 404 | A version stored before the artifact became a model. |
| `model_read_not_yours`, `model_read_not_an_input`, `model_read_outside_input`, `model_training_set_changed`, `model_feature_columns`, `model_record_invalid` | 422 | The record is refused ([Who may store a version](#who-may-store-a-version)). |
| `model_feature_columns_added` | 409 | A feature table taken whole got columns between the start of the task and its read; another attempt names them. |
| `model_feature_columns_unknown` | 409 | The columns a feature table had at the read cannot be found. |
| `model_version_pointed` | 409 | A version deleted by hand is the one a [pointer](#pointers) names. |
| `model_pointer_not_found` | 404 | A [pointer](#pointers) read by name does not stand in the environment, or (for its history) never stood there. |
| `drift_days_out_of_range` | 422 | `days` of a model's drift list is outside 1 to `LAKANA_HEALTH__RETENTION_DAYS`. |
| `ab_test_not_found` | 404 | No [A/B test](#reading-a-models-ab-tests) of that name ever ran on the model in the environment. |

Any other refusal has the default code of its kind, such as `not_found`, `permission_denied`,
`invalid` or, for a request that does not fit the route (a `limit` above 1,000),
`invalid_request`. New codes may appear; treat one you do not know by the status.

## REST

Fifteen routes under `/api/v1/environments/{env}`. `{path}` is the namespace and `{name}` the model.
The file's begin, blobs and download are the [artifact routes](artifacts.md#rest).

| Method and path | Action | Required permission |
|---|---|---|
| `POST /namespaces/{path}/models/{name}/uploads/{upload_id}/commit` | Turn a complete artifact upload into the model's next version, with the record in the body as `{"record": {...}, "sources": [...]}`. Answers the version (201). | The bound task token of a run of the asset that trains the model, with `WRITE_TABLE` |
| `GET /models` (optional `namespace`, `limit`, `cursor` queries) | List the models you may read: `{items: [{name, namespace, uuid, current_version, versions, latest_format, runs_code_versions, defined_by}], next_cursor}`. `limit` is 1 to 1,000 (default 100). | `READ_ENVIRONMENT`, then `READ_TABLE` for each |
| `GET /namespaces/{path}/models/{name}` | Show one model. | `READ_TABLE` |
| `GET /namespaces/{path}/models/{name}/versions` (optional `limit`, `cursor` queries) | List the versions with their records, newest first, deleted ones included, without files and features: `{items: [...], next_cursor}`. `limit` is 1 to 1,000 (default 100). | `READ_TABLE` |
| `GET /namespaces/{path}/models/{name}/versions/{version}` | Show one version with its files, features and record; `{version}` is a number or `current` (the highest live model version). | `READ_TABLE` |
| `GET /namespaces/{path}/models/{name}/versions/{version}/profile` | The version's [training profile](#drift): `{version, state, profiled_at, training_sets: [{parameter, rows, sampled, columns}]}`, each column as in a [table's profile](table-health.md#read-a-tables-profiles). `state` is `ready`, `due`, `failed` or `none`, an open list. | `READ_TABLE` |
| `GET /namespaces/{path}/models/{name}/drift` (optional `version`, `kind`, `column`, `state`, `run_id`, `days`, `limit`, `cursor` queries) | The model's [drift](#drift) results, newest judged first, then by version, kind and column: `{items: [{id, version, pointer, run_id, kind, column, segment, state, measure, observed, band, alert, table, scoring_set, snapshots, observed_at}], next_cursor}`. `days` is 1 to `LAKANA_HEALTH__RETENTION_DAYS` (default 30), `limit` 1 to 1,000 (default 100). `kind`, `state`, `measure` and `observed.reason` are open lists. | `READ_TABLE` |
| `GET /namespaces/{path}/models/{name}/pointers` (optional `limit`, `cursor` queries) | List the [pointers](#pointers) that stand, by name: `{items: [{pointer, version, set_at, commit_sha, deployed_by, project_version_id}], next_cursor}`. `limit` is 1 to 1,000 (default 100). | `READ_TABLE` |
| `GET /namespaces/{path}/models/{name}/pointers/{pointer}` | Show one pointer as the list does, plus `version_record`: the version it names, with its files and record, without features. 404 `model_pointer_not_found` when it does not stand. | `READ_TABLE` |
| `GET /namespaces/{path}/models/{name}/pointers/{pointer}/history` (optional `limit`, `cursor` queries) | Every move of one pointer, newest first: `{items: [{pointer, from, to, change, at, commit_sha, deployed_by, project_version_id}], next_cursor}`. `change` is `set`, `moved`, `claimed` or `removed`, an open list as in a deploy's `pointer_moves`. 404 `model_pointer_not_found` when it never stood. | `READ_TABLE` |
| `GET /namespaces/{path}/models/{name}/ab-tests` (optional `status`, `limit`, `cursor` queries) | The model's [A/B tests](#reading-a-models-ab-tests), the newest started first: `{items: [{name, status, arms, started_at, started_commit, started_by, ended_at, sizes, hidden_tables}], next_cursor}`. `status` is `running` or `ended` (an open list); `sizes` is `{run_id, recorded_at, arms: [{arm, table, entities, rows}]}` of the newest run you may see, or `null`. | `READ_TABLE`; sizes need `READ_TABLE` on their table |
| `GET /namespaces/{path}/models/{name}/ab-tests/{test}` | One test, as the list shows it. 404 `ab_test_not_found` when it never ran. | `READ_TABLE` |
| `GET /namespaces/{path}/models/{name}/ab-tests/{test}/history` (optional `limit`, `cursor` queries) | Every change, newest first: `{items: [{change, before, after, moved_share, at, commit_sha, deployed_by}], next_cursor}`, the fields of a deploy's `ab_test_changes`. | `READ_TABLE` |
| `GET /namespaces/{path}/models/{name}/ab-tests/{test}/runs` (optional `limit`, `cursor` queries) | The group sizes of every scoring run, newest recorded first: `{items: [{run_id, recorded_at, table, arm, entities, rows}], next_cursor, hidden_tables}`. | `READ_TABLE`; each item needs `READ_TABLE` on its table |
| `GET /namespaces/{path}/models/{name}/comparisons` (optional `limit`, `cursor` queries) | The [comparison tables](#finding-the-comparison-tables) downstream of the model, by name: `{items: [{table, kind, by, columns}], next_cursor, truncated}`. `kind` is `metrics` or `groups`, an open list. `limit` is 1 to 1,000 (default 100). Names and columns only, never a row. | `READ_TABLE`; each table needs `READ_TABLE`, and the walk `READ_ENVIRONMENT` |

A version has every field of an artifact version, the fields of [What a version
records](#what-a-version-records), and `tracked` ([Params and metrics in
SQL](#params-and-metrics-in-sql)): `true` or `false` (`null` only for a version a development build stored
before this was added). A commit answers the version; when it says `tracked: false`,
the same commit again writes what is missing. `current_version` of a model is its highest live version that
carries a record. A model has `pointers` (`{"champion": 3}`), and a version the pointers that
name it (`["champion"]`); both are empty when none stands. A version has `drift`, the summary of
its newest scoring run (`{state, fired, checked_at, run_id}`), or `null` when it has no drift results and
in a commit's answer. `deployed_by` is a principal's name,
`null` once it is deleted and for a task token. The request body is limited like every JSON body
(1 MiB by default).

## SDK

`client.models`, `client.models.versions`, `client.models.pointers`, `client.models.drift`,
`client.models.ab_tests` and `client.models.comparisons`, in the Python SDK. Every method takes the environment first, then the
model's name; every optional argument is a keyword:

| Method | What it does |
|---|---|
| `models.list(environment, *, namespace=None, q=None, limit=None, cursor=None)` | One page of the models you may read: a `ModelPage` with `items` (`ModelInfo`) and `next_cursor`. A page is iterable, so `for model in client.models.list("prod")` walks it. |
| `models.iter(environment, *, namespace=None, q=None, page_size=100)` | Every model you may read, page after page. |
| `models.get(environment, qualified_name)` | One model, as `ModelInfo`. |
| `models.versions.list(environment, qualified_name, *, limit=None, cursor=None)` | One page of the versions, newest first: a `ModelVersionPage` of `ModelVersion` without features and files. |
| `models.versions.iter(environment, qualified_name, *, page_size=100)` | Every version, newest first, page after page. |
| `models.versions.get(environment, qualified_name, *, version=None)` | One version with its files, features and record; the current one when `version` is `None`. |
| `models.versions.profile(environment, qualified_name, *, version=None)` | The version's training profile, as `ModelProfile` (`version`, `state`, `profiled_at`, `training_sets` of `ModelTrainingProfile` with `ColumnProfile` columns); the current version's when `version` is `None`. |
| `models.drift.list(environment, qualified_name, *, version=None, kind=None, column=None, state=None, run_id=None, days=None, limit=None, cursor=None)` | One page of the drift results, newest first: a `ModelDriftPage` of `ModelDriftResult`. A `kind`, `state` or `measure` the SDK does not know is kept as text. |
| `models.drift.iter(environment, qualified_name, *, version=None, kind=None, column=None, state=None, run_id=None, days=None, page_size=100)` | Every drift result, newest first, page after page. |
| `models.pointers.list(environment, qualified_name, *, limit=None, cursor=None)` | One page of the pointers that stand, by name: a `ModelPointerPage` of `ModelPointer`. |
| `models.pointers.iter(environment, qualified_name, *, page_size=100)` | Every pointer, page after page. |
| `models.pointers.get(environment, qualified_name, pointer)` | One pointer, as `ModelPointer` with `version_record`, the `ModelVersion` it names (without features). |
| `models.pointers.history(environment, qualified_name, pointer, *, limit=None, cursor=None)` | One page of the moves of a pointer, newest first: a `ModelPointerMovePage` of `ModelPointerMove` (`from_version`, `to_version`, `change`, `at`, `commit_sha`, `deployed_by`, `project_version_id`). A `change` the SDK does not know is kept as text. |
| `models.pointers.iter_history(environment, qualified_name, pointer, *, page_size=100)` | Every move, newest first, page after page. |
| `models.ab_tests.list(environment, qualified_name, *, status=None, limit=None, cursor=None)` / `.iter(...)` | One page of the model's [A/B tests](#reading-a-models-ab-tests), the newest started first: an `AbTestPage` of `AbTest`; `iter` walks every page. |
| `models.ab_tests.get(environment, qualified_name, test)` | One test, as `AbTest`, with `sizes` (`AbTestSizes`) and `hidden_tables`. |
| `models.ab_tests.history(environment, qualified_name, test, *, limit=None, cursor=None)` / `.iter_history(...)` | One page of the test's changes, newest first: an `AbTestHistoryPage` of `AbTestHistoryEntry`. |
| `models.ab_tests.runs.list(environment, qualified_name, test, *, limit=None, cursor=None)` / `.iter(...)` | One page of group sizes, newest recorded first: an `AbTestRunPage` of `AbTestRun`, with `hidden_tables`. |
| `models.comparisons.list(environment, qualified_name, *, limit=None, cursor=None)` / `.iter(...)` | One page of the [comparison tables](#finding-the-comparison-tables) downstream of the model, by name: a `ModelComparisonPage` of `ModelComparison` (`table`, `kind`, `by`, `columns`), with `truncated`; `iter` walks every page. A `kind` the SDK does not know is kept as text. |
| `models.store(environment, qualified_name, path, *, record, sources=None)` | Store a model file with its record. Only the task harness of a model asset calls it; anyone else is refused. When the commit answers `tracked: false`, it sends the same commit once more. |

A `ModelVersion` has `artifact` (the `ArtifactVersion`, with its files and run), `version`,
`format`, `runs_code`, `library`, `library_version`, `model_class`, `features`,
`feature_names`, `training_sets`, `inputs`, `restricted`, `params`, `metrics`, `tracked`,
`pointers` and `drift` (a `ModelDriftSummary`, or `None`); a `ModelInfo` has `pointers`,
`trained_at` and `drift` too, and a `ModelDriftSummary` names its `version`. Every method is
listed with its parameters and errors in the [SDK reference](sdk/models.md).

## Audit events

Storing a version records two events in one transaction: the artifact's own
`ARTIFACT_VERSION_ADDED` (see [Artifacts](artifacts.md#audit-events)) and:

| Event | When | Detail |
|---|---|---|
| `MODEL_VERSION_ADDED` | A model version is stored. | `artifact`, `version`, `format`, `runs_code`, `library`, `task_run_id`, `commit_sha`, `principal` |
| `MODEL_POINTER_MOVED` | A deploy or rollback sets, moves, claims or removes a [pointer](#pointers), or an undeploy removes one. | `model`, `pointer`, `from`, `to`, `change`, `commit_sha`, `project_version_id` (both `null` for an undeploy), `principal` |
| `MODEL_AB_TEST_CHANGED` | A deploy or rollback starts, changes the share of, ends or resumes an [A/B test](#ab-tests), or an undeploy ends one. | `model`, `test`, `change`, `arms_before`, `arms_after` (pointer → share in basis points, `null` when no test stood or it ends), `moved_share`, `commit_sha`, `project_version_id` (both `null` for an undeploy), `principal` |

`runs_code` and `principal` say who stored a version that runs code when loaded. Deleting a
version or dropping the model records the artifact's events. Each append of a version's params
or metrics is a `TABLE_WRITE` of its table by the run principal, and every refused write to the
two tables a `PROTECTED_WRITE_DENIED` with `reason: model_tracking`.
