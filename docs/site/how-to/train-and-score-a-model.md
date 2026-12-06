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
LightGBM and XGBoost and scores with each.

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
returns the trained model in `lakana.Model`, with the columns it takes:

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
    x, y = train.select(FEATURES).to_numpy(), train["churned"].to_numpy()
    model = make_pipeline(Clip(upper=500.0), StandardScaler(), LogisticRegression(C=1.0))
    model.fit(x, y)
    lakana.log_metrics(train_accuracy=float(model.score(x, y)))
    return lakana.Model(model, params={"C": 1.0, "clip": 500.0}, features=FEATURES)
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
`gold.churn_model` fails before the version is stored, with this message:

<!-- output -->
```text
the model holds types that skops loads only when trusted: churn.clip.Clip. If you trust them, add them to models.skops_trusted in lakana.yaml and deploy; otherwise build the model from types skops knows
```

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
│ 1             │ 2000      │ 0.15    │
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
lakana model version gold.churn_model --env dev
```

<!-- output: model-registry#version -->
```text
┌───────────────┬────────────────────────────────────────────────────────────────┐
│ version       │ 1                                                              │
│ created_at    │ 2026-12-06T06:56:46.910030Z                                    │
│ format        │ skops                                                          │
│ runs_code     │ False                                                          │
│ library       │ scikit-learn 1.9.1                                             │
│ model_class   │ sklearn.pipeline.Pipeline                                      │
│ features      │ tenure_days (double), orders_90d (double), plan_price (double) │
│ training_sets │ train: gold.churn_spine with gold.customer_features            │
│ params        │ C=1.0, clip=500.0                                              │
│ metrics       │ train_accuracy=0.9125                                          │
│ restricted    │                                                                │
│ commit_sha    │ fec8198759ef337b6f84e3b447feeb4a4bae317f                       │
│ run_id        │ 66d8576a-6dde-4c23-bda3-8b6845a6d483                           │
│ deleted_at    │                                                                │
└───────────────┴────────────────────────────────────────────────────────────────┘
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

## What to know next

- Each run of the scoring asset loads the version its own run stored, else the current one. To
  hold on to one version, pin it: `"gold.churn_model@7"`. Version numbers belong to one
  environment, so the deploy refuses a pin to a version the environment does not have
  ([Pinned versions](../reference/models.md#pinned-versions)).
- A model stored with pickle runs code when it is loaded; a scoring asset loads one only when its
  own `lakana.yaml` lists the model under `models.load_pickle`
  ([Loading a model](../reference/models.md#loading-a-model)).
- Every message a model input or a scoring set can fail with, and what to do:
  [Models](../reference/models.md).
