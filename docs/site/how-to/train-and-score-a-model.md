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
```

<!-- source: docs/examples/model-registry/run.sh#scores -->
```bash
lakana sql "SELECT model_version, count(*) AS customers, round(avg(churn_score), 2) AS average FROM gold.churn_scores GROUP BY model_version"
```

<!-- output: model-registry#scores -->
```text
```

## See what each version was trained on

<!-- source: docs/examples/model-registry/run.sh#list -->
```bash
lakana model list --env dev
```

<!-- output: model-registry#list -->
```text
```

<!-- source: docs/examples/model-registry/run.sh#version -->
```bash
lakana model version gold.churn_model --env dev
```

<!-- output: model-registry#version -->
```text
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
