# Train a model and score with its features

A model asset stores each trained model as a version that remembers what it was trained on: the
training set's tables at the snapshots it read, the feature columns in order, the run, the commit,
the params and the metrics. A scoring asset then names that model as an input and gets it back
loaded, with exactly those features joined to the rows it scores, the same point-in-time way the
training set joined them. A model trained again on other columns is scored with those, without a
change to the scoring asset.

The shortest path is three files: a training set's model asset that returns `lakana.Model`, a
scoring asset that reads the model and `lakana.scoring_set(...)`, and, when the model holds a type
of your own, one line in `lakana.yaml`. The example on this page is in
`docs/examples/model-registry`, and is tested: it trains the same churn model with scikit-learn,
LightGBM and XGBoost and scores with each, then trains a challenger, compares it with the champion
on the same rows and promotes it ([Promote a challenger](#promote-a-challenger)).

## Add the model libraries to the project

Lakana brings no model library. List the ones your models use in the project's
`pyproject.toml`, next to `lakana[assets]`, and run `uv lock`:

<!-- source: docs/examples/model-registry/project/pyproject.toml -->
```toml
[project]
name = "churn"
version = "0.1.0"
requires-python = ">=3.11"
dependencies = [
  "lakana[assets]==<version>",
  "scikit-learn>=1.5,<2",
  "skops>=0.10,<1",
  "lightgbm>=4.3,<5",
  "xgboost-cpu>=2.1,<4",
]

```

`<version>` is the version of the Lakana instance, as `lakana init` wrote it.

## Train the model

A model asset declares `output="model"`, reads a [training set](build-a-training-set.md) and
returns the trained model in `lakana.Model`, with the columns it takes. This one keeps one
customer in ten out of the fit and logs how the model does on them with `lakana.evaluate`, so
every version records comparable metrics:

<!-- source: docs/examples/model-registry/project/assets/gold/churn_model.py -->
```python
import polars as pl
from sklearn.linear_model import LogisticRegression
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler

import lakana
from churn.clip import Clip
from lakana import asset

FEATURES = ["tenure_days", "orders_90d", "plan_price"]
C = 1.0


@asset(
    inputs={
        "train": lakana.training_set(
            spine="gold.churn_spine", features=["gold.customer_features"]
        )
    },
    output="model",
    keep_versions=5,
)
def churn_model(train: pl.DataFrame) -> lakana.Model:
    """Who is likely to stop ordering in the next 30 days."""
    held_out = pl.col("customer_id").str.ends_with("0")
    fit, holdout = train.filter(~held_out), train.filter(held_out)
    model = make_pipeline(Clip(upper=500.0), StandardScaler(), LogisticRegression(C=C))
    model.fit(fit.select(FEATURES).to_numpy(), fit["churned"].to_numpy())
    scores = model.predict_proba(holdout.select(FEATURES).to_numpy())[:, 1]
    lakana.log_metrics(lakana.evaluate(holdout["churned"], scores, task="classification"))
    return lakana.Model(model, params={"C": C, "clip": 500.0}, features=FEATURES)
```

The pipeline is stored with skops, a format whose loading runs no code it carries. Its first step
is a transformer of the project's own, in `src/`:

<!-- source: docs/examples/model-registry/project/src/churn/clip.py -->
```python
"""A transformer of the project's own: skops loads it only when lakana.yaml trusts it."""

import numpy as np
from sklearn.base import BaseEstimator, TransformerMixin


class Clip(TransformerMixin, BaseEstimator):
    """Cap every value at `upper`, so a few very old customers do not dominate."""

    def __init__(self, upper: float = 500.0) -> None:
        self.upper = upper

    def fit(self, x: np.ndarray, y: np.ndarray | None = None) -> "Clip":
        return self

    def transform(self, x: np.ndarray) -> np.ndarray:
        return np.minimum(x, self.upper)
```

skops loads only the types it knows. Until `lakana.yaml` trusts `churn.clip.Clip`, the run of
`gold.churn_model` fails before the version is stored, with the message ``the model holds types
that skops loads only when trusted: churn.clip.Clip. If you trust them, add them to
models.skops_trusted in lakana.yaml and deploy; otherwise build the model from types skops
knows``.

Trust it, commit and deploy:

<!-- source: docs/examples/model-registry/run.sh#trust -->
```bash
cat >> lakana.yaml <<'EOF'
models:
  skops_trusted: [churn.clip.Clip]
EOF
git commit -qam "Trust the churn pipeline's own transformer"
lakana deploy --env dev
```

## Score with the model's features

A scoring asset names the model as an input and its rows as `lakana.scoring_set(spine=...,
model=...)`, where `model=` is the parameter of the model input:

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

`model` arrives as a `lakana.Model`: `model.model` is the loaded pipeline, `model.feature_names`
the columns it was trained on, `model.version` the version loaded. `rows` holds every row of
`silver.customers` and then exactly those feature columns, in the model's order, as of the run's
time. The scoring asset never lists the features: Lakana takes them from the version it loads.

Run the project:

<!-- source: docs/examples/model-registry/run.sh#run -->
```bash
lakana run --env dev
```

<!-- output: model-registry#run -->
```text
66d8576a-6dde-4c23-bda3-8b6845a6d483
gold.churn_model  pending
gold.churn_model_gbm  pending
gold.churn_model_xgb  pending
gold.churn_scores  pending
gold.churn_scores_gbm  pending
gold.churn_scores_xgb  pending
gold.churn_spine  pending
gold.customer_features  pending
silver.customers  pending
silver.customers  running  attempt 1/3
gold.churn_spine  running  attempt 1/3
gold.customer_features  ready  Ready, and the only worker is busy. Queued queries and deploys are served first.
silver.customers  succeeded  attempt 1/3  1.0s
gold.churn_model  running  attempt 1/3
gold.churn_model_gbm  ready  Ready, and the only worker is busy. Queued queries and deploys are served first.
gold.churn_model_xgb  ready  Ready, and the only worker is busy. Queued queries and deploys are served first.
gold.churn_spine  succeeded  attempt 1/3  0.0s
gold.customer_features  succeeded  attempt 1/3  1.0s
gold.churn_model  succeeded  attempt 1/3  4.0s
gold.churn_model_xgb  running  attempt 1/3
gold.churn_scores  ready  Ready, and the only worker is busy. Queued queries and deploys are served first.
gold.churn_model_gbm  running  attempt 1/3
gold.churn_model_xgb  succeeded  attempt 1/3  9.0s
gold.churn_scores_xgb  ready  Ready, and the only worker is busy. Queued queries and deploys are served first.
gold.churn_model_gbm  succeeded  attempt 1/3  7.0s
gold.churn_scores  running  attempt 1/3
gold.churn_scores_gbm  ready  Ready, and the only worker is busy. Queued queries and deploys are served first.
gold.churn_scores  succeeded  attempt 1/3  3.0s
gold.churn_scores_gbm  running  attempt 1/3
gold.churn_scores_xgb  succeeded  attempt 1/3  3.0s
gold.churn_scores_gbm  succeeded  attempt 1/3  3.0s
Run 66d8576a-6dde-4c23-bda3-8b6845a6d483 succeeded
┏━━━━━━━━━━━━━━━━━━━━━━━━┳━━━━━━━━━━━┳━━━━━━━━━┳━━━━━━━━━━┳━━━━━━┳━━━━━━━┓
┃ asset                  ┃ status    ┃ attempt ┃ duration ┃ rows ┃ error ┃
┡━━━━━━━━━━━━━━━━━━━━━━━━╇━━━━━━━━━━━╇━━━━━━━━━╇━━━━━━━━━━╇━━━━━━╇━━━━━━━┩
│ gold.churn_model       │ succeeded │ 1/3     │ 4.0s     │      │       │
│ gold.churn_model_gbm   │ succeeded │ 1/3     │ 7.0s     │      │       │
│ gold.churn_model_xgb   │ succeeded │ 1/3     │ 9.0s     │      │       │
│ gold.churn_scores      │ succeeded │ 1/3     │ 3.0s     │ 2000 │       │
│ gold.churn_scores_gbm  │ succeeded │ 1/3     │ 3.0s     │ 2000 │       │
│ gold.churn_scores_xgb  │ succeeded │ 1/3     │ 3.0s     │ 2000 │       │
│ gold.churn_spine       │ succeeded │ 1/3     │ 0.0s     │ 2000 │       │
│ gold.customer_features │ succeeded │ 1/3     │ 1.0s     │ 2000 │       │
│ silver.customers       │ succeeded │ 1/3     │ 1.0s     │ 2000 │       │
└────────────────────────┴───────────┴─────────┴──────────┴──────┴───────┘

gold.churn_spine           passed   2 of 2 checks passed
  key_not_null (generated) passed
  key_unique (generated)   passed
gold.customer_features     passed   2 of 2 checks passed
  key_not_null (generated) passed
  key_unique (generated)   passed
silver.customers           passed   2 of 2 checks passed
  key_not_null (generated) passed
  key_unique (generated)   passed
```

<!-- source: docs/examples/model-registry/run.sh#scores -->
```bash
lakana sql "SELECT model_version, count(*) AS customers, round(avg(churn_score), 2) AS average FROM gold.churn_scores GROUP BY model_version"
```

<!-- output: model-registry#scores -->
```text
┏━━━━━━━━━━━━━━━┳━━━━━━━━━━━┳━━━━━━━━━┓
┃ model_version ┃ customers ┃ average ┃
┡━━━━━━━━━━━━━━━╇━━━━━━━━━━━╇━━━━━━━━━┩
│ 1             │ 2000      │ 0.14    │
└───────────────┴───────────┴─────────┘
1 rows
```

## See what each version was trained on

<!-- source: docs/examples/model-registry/run.sh#list -->
```bash
lakana model list --env dev
```

<!-- output: model-registry#list -->
```text
┏━━━━━━━━━━━━━━━━━┳━━━━━━━━━━━┳━━━━━━━━━━━━━━━━━┳━━━━━━━━━━┳━━━━━━━━━━┳━━━━━━━━━━━┓
┃ name            ┃ namespace ┃ current_version ┃ versions ┃ format   ┃ runs_code ┃
┡━━━━━━━━━━━━━━━━━╇━━━━━━━━━━━╇━━━━━━━━━━━━━━━━━╇━━━━━━━━━━╇━━━━━━━━━━╇━━━━━━━━━━━┩
│ churn_model     │ gold      │ 1               │ 1        │ skops    │ 0         │
│ churn_model_gbm │ gold      │ 1               │ 1        │ lightgbm │ 0         │
│ churn_model_xgb │ gold      │ 1               │ 1        │ xgboost  │ 0         │
└─────────────────┴───────────┴─────────────────┴──────────┴──────────┴───────────┘
Not shown: defined in. Use --output json to see it.
```

<!-- source: docs/examples/model-registry/run.sh#version -->
```bash
lakana model version show gold.churn_model --env dev
```

<!-- output: model-registry#version -->
```text
┌───────────────┬──────────────────────────────────────────────────────────────────────────────────────────────────────┐
│ version       │ 1                                                                                                    │
│ created_at    │ 2026-12-11T07:42:52.119340Z                                                                          │
│ format        │ skops                                                                                                │
│ runs_code     │ False                                                                                                │
│ library       │ scikit-learn 1.10.0                                                                                  │
│ model_class   │ sklearn.pipeline.Pipeline                                                                            │
│ features      │ tenure_days (double), orders_90d (double), plan_price (double)                                       │
│ training_sets │ train: gold.churn_spine with gold.customer_features                                                  │
│ params        │ C=1.0, clip=500.0                                                                                    │
│ metrics       │ accuracy=0.915, auc=0.691445, brier=0.089859, f1=0.585366, log_loss=0.379216, positive_rate=0.065,   │
│               │ precision=0.923077, recall=0.428571                                                                  │
│ restricted    │                                                                                                      │
│ drift         │ ok in run 006919fd-3722-4797-a26e-390136bc9ec6, 2026-12-11 07:43 UTC                                 │
│ commit_sha    │ 14b2f63592d5579779bfa630a04afce9d1736565                                                             │
│ run_id        │ 006919fd-3722-4797-a26e-390136bc9ec6                                                                 │
│ deleted_at    │                                                                                                      │
└───────────────┴──────────────────────────────────────────────────────────────────────────────────────────────────────┘
```

The other two models of the example are LightGBM and XGBoost, stored in each library's own format
and scored the same way:

<!-- source: docs/examples/model-registry/project/assets/gold/churn_model_gbm.py -->
```python
import lightgbm
import polars as pl

import lakana
from lakana import asset

FEATURES = ["tenure_days", "orders_90d", "plan_price"]


@asset(
    inputs={
        "train": lakana.training_set(
            spine="gold.churn_spine", features=["gold.customer_features"]
        )
    },
    output="model",
)
def churn_model_gbm(train: pl.DataFrame) -> lakana.Model:
    """The churn model as gradient-boosted trees, stored in LightGBM's own text format."""
    model = lightgbm.LGBMClassifier(n_estimators=20, verbose=-1)
    model.fit(train.select(FEATURES).to_numpy(), train["churned"].to_numpy())
    return lakana.Model(model, params={"n_estimators": 20}, features=FEATURES)
```

<!-- source: docs/examples/model-registry/project/assets/gold/churn_scores_gbm.py -->
```python
import polars as pl

import lakana
from lakana import asset


@asset(
    inputs={
        "model": "gold.churn_model_gbm",
        "rows": lakana.scoring_set(spine="silver.customers", model="model"),
    }
)
def churn_scores_gbm(model: lakana.Model, rows: pl.DataFrame) -> pl.DataFrame:
    """Each customer's churn score by the LightGBM model, which loads as a lightgbm.Booster."""
    x = rows.select(model.feature_names).to_numpy()
    return rows.select("customer_id").with_columns(churn_score=pl.Series(model.model.predict(x)))
```

A LightGBM model comes back as a `lightgbm.Booster`, so the scoring asset calls `predict`; an
XGBoost classifier comes back as its own class.

## Promote a challenger

A challenger is a new version of the model that you want to judge before it decides anything.
Lakana scores it beside the champion, on the same rows in the same run, and marks its rows not to
act on; a comparison asset turns both into metrics in a table; and promoting it is a commit to
`lakana.yaml` and a deploy, so the promotion is reviewed like any other change.

### Train the challenger on its own

The challenger here is the same asset with stronger regularisation: change `C = 1.0` to
`C = 0.1` in `assets/gold/churn_model.py`, commit, deploy and run only the model asset, which
stores version 3:

<!-- source: docs/examples/model-registry/run.sh#challenger -->
```bash
git commit -qam "Train a challenger with stronger regularisation"
lakana deploy --env dev
lakana run --env dev --select gold.churn_model
```

Train a model on its own, by hand or on a schedule, never in the run that scores with it: a
scoring run then always reads the version a pointer names, not one its own run just stored.

Every version logged its holdout metrics, which are rows of `gold.churn_model__metrics`:

<!-- source: docs/examples/model-registry/run.sh#metrics -->
```bash
lakana sql "SELECT name, round(max(value) FILTER (WHERE version = 2), 3) AS version_2, round(max(value) FILTER (WHERE version = 3), 3) AS version_3 FROM gold.churn_model__metrics GROUP BY name ORDER BY name"
```

<!-- output: model-registry#metrics -->
```text
┏━━━━━━━━━━━━━━━┳━━━━━━━━━━━┳━━━━━━━━━━━┓
┃ name          ┃ version_2 ┃ version_3 ┃
┡━━━━━━━━━━━━━━━╇━━━━━━━━━━━╇━━━━━━━━━━━┩
│ accuracy      │ 0.915     │ 0.915     │
│ auc           │ 0.691     │ 0.691     │
│ brier         │ 0.09      │ 0.091     │
│ f1            │ 0.585     │ 0.585     │
│ log_loss      │ 0.379     │ 0.374     │
│ positive_rate │ 0.065     │ 0.065     │
│ precision     │ 0.923     │ 0.923     │
│ recall        │ 0.429     │ 0.429     │
└───────────────┴───────────┴───────────┘
8 rows
```

### Score it in shadow

Name the versions with pointers, under the environment in `lakana.yaml`: `champion` is the
version whose scores are acted on, `challenger` the one to judge.

<!-- source: docs/examples/model-registry/challenger/pointers.yaml -->
```yaml
environments:
  prod:
    secrets_scan: block
  dev:
    models:
      pointers:
        gold.churn_model: {champion: 2, challenger: 3}
```

To judge the challenger you need rows whose outcome you know. `gold.churn_holdout` holds the
customers the model never trained on, a month later, with whether each churned:

<!-- source: docs/examples/model-registry/challenger/assets/gold/churn_holdout.sql -->
```sql
/* lakana
description: Customers the churn model never trained on, a month later, and whether each churned.
kind: fact
grain: One row per customer and moment.
key: [customer_id, as_of]
time: as_of
columns:
  churned: Whether the customer stopped ordering in the 30 days after `as_of`; the label.
*/
SELECT
  customer_id,
  DATE '2026-03-01' AS as_of,
  (n * 37 % 700 < 220 AND n * 11 % 13 < 4) OR n % 19 = 0 AS churned
FROM silver.customers
WHERE n % 10 = 0
```

The scoring asset acts on `champion` and scores `challenger` in shadow. It is written for one
model: Lakana calls it once per pointer, each time with that pointer's version and its features,
and writes the rows of both calls to one table. `lakana.prediction_columns()` adds the columns
that tell them apart (`model_version`, `model_pointer`, `act` and `scored_at`):

<!-- source: docs/examples/model-registry/challenger/assets/gold/churn_holdout_scores.py -->
```python
import polars as pl

import lakana
from lakana import asset


@asset(
    inputs={
        "model": lakana.model_input("gold.churn_model", act="champion", shadow=["challenger"]),
        "rows": lakana.scoring_set(spine="gold.churn_holdout", model="model", time="as_of"),
    },
    predictions=lakana.prediction_columns(),
    drift={"columns": ["churn_score"]},
)
def churn_holdout_scores(model: lakana.Model, rows: pl.DataFrame) -> pl.DataFrame:
    """Each held-out customer's churn score, by the champion and by the challenger in shadow."""
    x = rows.select(model.feature_names).to_numpy()
    return rows.select("customer_id", "as_of", "churned").with_columns(
        churn_score=pl.Series(model.model.predict_proba(x)[:, 1])
    )
```

The comparison asset reads those rows and computes the metrics per version and pointer with
`lakana.compare`:

<!-- source: docs/examples/model-registry/challenger/assets/gold/churn_comparison.py -->
```python
import polars as pl

import lakana
from lakana import asset


@asset(inputs={"scores": "gold.churn_holdout_scores"})
def churn_comparison(scores: pl.DataFrame) -> pl.DataFrame:
    """The champion's and the challenger's metrics on the same held-out customers."""
    return lakana.compare(
        scores,
        label="churned",
        prediction="churn_score",
        by=["model_version", "model_pointer"],
        task="classification",
    )
```

In the same commit, change the model input of `gold.churn_scores` to
`"gold.churn_model@champion"`, so that it scores with the champion rather than the latest
version. Commit and deploy. The deploy checks that both versions exist in `dev` and lists the
pointers it sets:

<!-- source: docs/examples/model-registry/run.sh#pointers -->
```bash
git add -A
git commit -qm "Score the challenger in shadow and compare it with the champion"
lakana deploy --env dev
```

<!-- output: model-registry#pointers -->
```text
Queued deploy b60eb9fa-aea1-4565-b378-1da9aef48238
Deployed churn in dev at e933748904ec548599e9dbfe420d18f8aa9d1c9a
┏━━━━━━━━━━━━━┳━━━━━━━━━━━━━━━━━━━━━━━━━━━┓
┃ change      ┃ table                     ┃
┡━━━━━━━━━━━━━╇━━━━━━━━━━━━━━━━━━━━━━━━━━━┩
│ added       │ gold.churn_comparison     │
│ added       │ gold.churn_holdout        │
│ added       │ gold.churn_holdout_scores │
│ sql_changed │ gold.churn_scores         │
└─────────────┴───────────────────────────┘
Checks:
  gold.churn_holdout: key_not_null (generated), key_unique (generated)
  gold.churn_spine: key_not_null (generated), key_unique (generated)
  gold.customer_features: key_not_null (generated), key_unique (generated)
  silver.customers: key_not_null (generated), key_unique (generated)
Model pointers:
  gold.churn_model challenger: set to 3
  gold.churn_model champion: set to 2
Hint: run 'lakana run --env dev' to run what you just deployed.
```

Run the holdout, its scores and the comparison:

<!-- source: docs/examples/model-registry/run.sh#compare -->
```bash
lakana run --env dev --select 'gold.churn_holdout*' --select gold.churn_comparison
```

Each customer now has a row from each pointer, and only the champion's are to be acted on; a
downstream asset that acts on the scores reads `WHERE act`:

<!-- source: docs/examples/model-registry/run.sh#shadow-rows -->
```bash
lakana sql "SELECT model_version, model_pointer, act, count(*) AS customers FROM gold.churn_holdout_scores GROUP BY ALL ORDER BY model_version"
```

<!-- output: model-registry#shadow-rows -->
```text
┏━━━━━━━━━━━━━━━┳━━━━━━━━━━━━━━━┳━━━━━━━┳━━━━━━━━━━━┓
┃ model_version ┃ model_pointer ┃ act   ┃ customers ┃
┡━━━━━━━━━━━━━━━╇━━━━━━━━━━━━━━━╇━━━━━━━╇━━━━━━━━━━━┩
│ 2             │ champion      │ True  │ 200       │
│ 3             │ challenger    │ False │ 200       │
└───────────────┴───────────────┴───────┴───────────┘
2 rows
```

The comparison table holds one row per version, pointer and metric, computed on the same 200
customers:

<!-- source: docs/examples/model-registry/run.sh#comparison -->
```bash
lakana sql "SELECT metric, round(max(value) FILTER (WHERE model_pointer = 'champion'), 3) AS champion, round(max(value) FILTER (WHERE model_pointer = 'challenger'), 3) AS challenger FROM gold.churn_comparison GROUP BY metric ORDER BY metric"
```

<!-- output: model-registry#comparison -->
```text
┏━━━━━━━━━━━━━━━┳━━━━━━━━━━┳━━━━━━━━━━━━┓
┃ metric        ┃ champion ┃ challenger ┃
┡━━━━━━━━━━━━━━━╇━━━━━━━━━━╇━━━━━━━━━━━━┩
│ accuracy      │ 0.915    │ 0.915      │
│ auc           │ 0.893    │ 0.894      │
│ brier         │ 0.071    │ 0.073      │
│ f1            │ 0.585    │ 0.585      │
│ log_loss      │ 0.253    │ 0.257      │
│ positive_rate │ 0.065    │ 0.065      │
│ precision     │ 0.923    │ 0.923      │
│ recall        │ 0.429    │ 0.429      │
└───────────────┴──────────┴────────────┘
8 rows
```

### Promote it

Lakana gives the comparison; the decision is yours. To promote version 3, change the pointer line
in `lakana.yaml` to `gold.churn_model: {champion: 3}`, commit and deploy:

<!-- source: docs/examples/model-registry/run.sh#promote -->
```bash
git commit -qam "Promote version 3 of the churn model to champion"
lakana deploy --env dev
```

<!-- output: model-registry#promote -->
```text
Queued deploy 7d388454-ad9c-4307-bc86-b1a25c9db2ef
Deployed churn in dev at 19d4416eb6da805ba1fb03a0e3625dddb4e5bd67
No changes.
Checks:
  gold.churn_holdout: key_not_null (generated), key_unique (generated)
  gold.churn_spine: key_not_null (generated), key_unique (generated)
  gold.customer_features: key_not_null (generated), key_unique (generated)
  silver.customers: key_not_null (generated), key_unique (generated)
Model pointers:
  gold.churn_model challenger: removed (was 3)
  gold.churn_model champion: 2 → 3
warning: Input `model` shadows pointer `challenger` of `gold.churn_model`, which dev does not set; its runs score without it until it is set.
Hint: run 'lakana run --env dev' to run what you just deployed.
```

Leaving `challenger` out removes it, so the next runs score with the champion alone until a new
challenger is set; the deploy warns about that. Rolling back is `git revert` of the commit and a
deploy. Every move is kept, with the commit that made it:

<!-- source: docs/examples/model-registry/run.sh#history -->
```bash
lakana model pointer history gold.churn_model champion --env dev
```

<!-- output: model-registry#history -->
```text
┏━━━━━━━━━━━━━━━━━━━━━━┳━━━━━━━━┳━━━━━━┳━━━━┳━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━┳━━━━━━━━━━━━━┓
┃ at                   ┃ change ┃ from ┃ to ┃ commit_sha                               ┃ deployed_by ┃
┡━━━━━━━━━━━━━━━━━━━━━━╇━━━━━━━━╇━━━━━━╇━━━━╇━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━╇━━━━━━━━━━━━━┩
│ 2026-12-09T12:52:54Z │ moved  │ 2    │ 3  │ 19d4416eb6da805ba1fb03a0e3625dddb4e5bd67 │ admin       │
│ 2026-12-09T12:52:29Z │ set    │      │ 2  │ e933748904ec548599e9dbfe420d18f8aa9d1c9a │ admin       │
└──────────────────────┴────────┴──────┴────┴──────────────────────────────────────────┴─────────────┘
```

The next run acts on version 3:

<!-- source: docs/examples/model-registry/run.sh#acted-rows -->
```bash
lakana sql "SELECT model_version, model_pointer, act, count(*) AS customers FROM gold.churn_holdout_scores GROUP BY ALL ORDER BY model_version"
```

<!-- output: model-registry#acted-rows -->
```text
┏━━━━━━━━━━━━━━━┳━━━━━━━━━━━━━━━┳━━━━━━┳━━━━━━━━━━━┓
┃ model_version ┃ model_pointer ┃ act  ┃ customers ┃
┡━━━━━━━━━━━━━━━╇━━━━━━━━━━━━━━━╇━━━━━━╇━━━━━━━━━━━┩
│ 3             │ champion      │ True │ 200       │
└───────────────┴───────────────┴──────┴───────────┘
1 rows
```

## Watch a model for drift

Each scoring run compares the features it scored with those the version was trained on, and each
prediction column named in `drift=` with that version's earlier runs. The holdout scoring asset
above names its prediction column with `drift={"columns": ["churn_score"]}`.
The comparison with the training data needs no setting: training a version profiles the features
of its training set. See that profile:

<!-- source: docs/examples/model-registry/run.sh#profile -->
```bash
lakana model profile show gold.churn_model --env dev
```

<!-- output: model-registry#profile -->
```text
Version 3, profiled 2026-12-11 07:44 UTC.
Training set train: 2000 rows, every row read.
┏━━━━━━━━━━━━━┳━━━━━━━━┳━━━━━━┳━━━━━━━┳━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━┓
┃ column      ┃ kind   ┃ rows ┃ nulls ┃ values                       ┃
┡━━━━━━━━━━━━━╇━━━━━━━━╇━━━━━━╇━━━━━━━╇━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━┩
│ tenure_days │ number │ 2000 │ 0.0 % │ median 348, p10–p90 69.9–629 │
│ orders_90d  │ number │ 2000 │ 0.0 % │ median 6, p10–p90 1–11       │
│ plan_price  │ number │ 2000 │ 0.0 % │ median 20, p10–p90 10–30     │
└─────────────┴────────┴──────┴───────┴──────────────────────────────┘
```

Now the source of `gold.customer_features` starts sending tenure in tenths of a day, ten times the
values the model was trained on. Commit, deploy and run the features and the scoring asset:

<!-- source: docs/examples/model-registry/run.sh#shift -->
```bash
git commit -qam "Tenure in tenths of a day"
lakana deploy --env dev
lakana run --env dev --select gold.customer_features --select gold.churn_holdout_scores
```

The run succeeds, and the scores are written: drift never stops a run. The scoring run judged
each feature against the training data, and `tenure_days` fired an alert. The scores moved with
it, so the predictions fired too, against the version's first run:

<!-- source: docs/examples/model-registry/run.sh#drift -->
```bash
lakana model drift list gold.churn_model --env dev --state fired
```

<!-- output: model-registry#drift -->
```text
┏━━━━━━━┳━━━━━━━━━┳━━━━━━━━━━┳━━━━━━━━━━━━┳━━━━━━━━━━━━━┳━━━━━━━━━┳━━━━━━━━━━┳━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━┓
┃ state ┃ version ┃ pointer  ┃ kind       ┃ column      ┃ segment ┃ value    ┃ alert                                   ┃
┡━━━━━━━╇━━━━━━━━━╇━━━━━━━━━━╇━━━━━━━━━━━━╇━━━━━━━━━━━━━╇━━━━━━━━━╇━━━━━━━━━━╇━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━┩
│ fired │ 3       │ champion │ feature    │ tenure_days │         │ PSI 3.69 │ gold.churn_model version 3 (champion):  │
│       │         │          │            │             │         │          │ feature tenure_days drifted from its    │
│       │         │          │            │             │         │          │ training data: median 3,500, at         │
│       │         │          │            │             │         │          │ training 348; middle 80 % 690–6,210, at │
│       │         │          │            │             │         │          │ training 69.9–629 (PSI 3.69, alerts     │
│       │         │          │            │             │         │          │ from 0.20; run                          │
│       │         │          │            │             │         │          │ e255bb94-1b44-4e3a-9580-0682cc9f8420,   │
│       │         │          │            │             │         │          │ 11 Dec 07:45 UTC); check what fills     │
│       │         │          │            │             │         │          │ tenure_days upstream, or train a new    │
│       │         │          │            │             │         │          │ version on recent data and move the     │
│       │         │          │            │             │         │          │ pointer to it                           │
│ fired │ 3       │ champion │ prediction │ churn_score │         │ PSI 0.91 │ gold.churn_model version 3 (champion):  │
│       │         │          │            │             │         │          │ predictions in churn_score drifted from │
│       │         │          │            │             │         │          │ its first run: median 0.0270436,        │
│       │         │          │            │             │         │          │ usually 0.0749553; middle 80 %          │
│       │         │          │            │             │         │          │ 0.00716339–0.120611, usually            │
│       │         │          │            │             │         │          │ 0.0121067–0.394547 (PSI 0.91, alerts    │
│       │         │          │            │             │         │          │ from 0.20; run                          │
│       │         │          │            │             │         │          │ e255bb94-1b44-4e3a-9580-0682cc9f8420,   │
│       │         │          │            │             │         │          │ 11 Dec 07:45 UTC); `lakana model drift  │
│       │         │          │            │             │         │          │ list gold.churn_model --env dev --run   │
│       │         │          │            │             │         │          │ e255bb94-1b44-4e3a-9580-0682cc9f8420    │
│       │         │          │            │             │         │          │ --kind feature` shows which features    │
│       │         │          │            │             │         │          │ moved; train a new version if they did  │
└───────┴─────────┴──────────┴────────────┴─────────────┴─────────┴──────────┴─────────────────────────────────────────┘
```

`lakana model version show` shows the same on the version's `drift` line: the worst state of its
latest scoring run. Leave out `--state` to see every result, `ok` ones included. Who may read the
results, how long they are kept and every value they can hold:
[Model drift](../reference/models.md#drift).

## What to know next

- Each run of the scoring asset loads the version its own run stored, else the current one. To
  hold on to one version, pin it: `"gold.churn_model@7"`. Version numbers belong to one
  environment, so the deploy refuses a pin to a version the environment does not have
  ([Pinned versions](../reference/models.md#pinned-versions)).
- A model stored with pickle runs code when it is loaded; a scoring asset loads one only when its
  own `lakana.yaml` lists the model under `models.load_pickle`
  ([Loading a model](../reference/models.md#loading-a-model)).
- Who may set a pointer, which version a run reads and what a shadow pointer may not do:
  [Pointers](../reference/models.md#pointers) and
  [Shadow scoring](../reference/models.md#shadow-scoring). Every metric `lakana.evaluate` and
  `lakana.compare` compute: [Comparing versions](../reference/models.md#comparing-versions).
- Every message a model input or a scoring set can fail with, and what to do:
  [Models](../reference/models.md).
