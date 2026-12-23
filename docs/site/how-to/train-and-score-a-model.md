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
on the same rows and promotes it ([Promote a challenger](#promote-a-challenger)), watches it for
drift, and runs an A/B test of a new challenger ([Run an A/B test](#run-an-ab-test)).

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
┏━━━━━━━━━━━━━━━━━┳━━━━━━━━━━━┳━━━━━━━━━━━━━━━━━┳━━━━━━━━━━┳━━━━━━━━━━┳━━━━━━━━━━━┳━━━━━━━┳━━━━━━━━━━━━━━━━━━━━━━┓
┃ name            ┃ namespace ┃ current_version ┃ versions ┃ format   ┃ runs_code ┃ drift ┃ trained              ┃
┡━━━━━━━━━━━━━━━━━╇━━━━━━━━━━━╇━━━━━━━━━━━━━━━━━╇━━━━━━━━━━╇━━━━━━━━━━╇━━━━━━━━━━━╇━━━━━━━╇━━━━━━━━━━━━━━━━━━━━━━┩
│ churn_model     │ gold      │ 1               │ 1        │ skops    │ 0         │ ok v1 │ 2026-12-12 09:30 UTC │
│ churn_model_gbm │ gold      │ 1               │ 1        │ lightgbm │ 0         │ ok v1 │ 2026-12-12 09:30 UTC │
│ churn_model_xgb │ gold      │ 1               │ 1        │ xgboost  │ 0         │ ok v1 │ 2026-12-12 09:30 UTC │
└─────────────────┴───────────┴─────────────────┴──────────┴──────────┴───────────┴───────┴──────────────────────┘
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

`lakana model compare` puts the two versions side by side on the metrics their training logged,
champion and challenger by default, and lists the comparison tables it finds downstream of the
model, each with the command that shows its rows:

<!-- source: docs/examples/model-registry/run.sh#model-compare -->
```bash
lakana model compare gold.churn_model --env dev
```

<!-- output: model-registry#model-compare -->
```text
┏━━━━━━━━━━━━━━━┳━━━━━━━━━━━━━━━━━━━━━━┳━━━━━━━━━━━━━━━━━━━━━━━━┓
┃ metric        ┃ version 2 (champion) ┃ version 3 (challenger) ┃
┡━━━━━━━━━━━━━━━╇━━━━━━━━━━━━━━━━━━━━━━╇━━━━━━━━━━━━━━━━━━━━━━━━┩
│ accuracy      │ 0.915                │ 0.915                  │
│ auc           │ 0.691445             │ 0.690615               │
│ brier         │ 0.089859             │ 0.0910026              │
│ f1            │ 0.585366             │ 0.585366               │
│ log_loss      │ 0.379216             │ 0.373941               │
│ positive_rate │ 0.065                │ 0.065                  │
│ precision     │ 0.923077             │ 0.923077               │
│ recall        │ 0.428571             │ 0.428571               │
└───────────────┴──────────────────────┴────────────────────────┘
Outcome comparisons:
  gold.churn_comparison  metrics by model_version, model_pointer
    lakana table preview gold.churn_comparison --env dev
```

In the web interface, the model's Compare page finds `gold.churn_comparison` downstream of the
model and shows the same rows beside the two versions' logged metrics
([Compare versions](look-at-a-model.md#5-compare-versions)).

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
No changes to list. Most settings in lakana.yaml apply without being listed.
Checks:
  gold.churn_holdout: key_not_null (generated), key_unique (generated)
  gold.churn_spine: key_not_null (generated), key_unique (generated)
  gold.customer_features: key_not_null (generated), key_unique (generated)
  silver.customers: key_not_null (generated), key_unique (generated)
Model pointers:
  gold.churn_model challenger: removed (was 3)
  gold.churn_model champion: 2 → 3
warning: gold.churn_holdout_scores: input `model` shadows pointer `challenger` of `gold.churn_model`, which dev does not set; its runs score without it until it is set.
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
each feature against the training data (`lakana run` returns once that is done), and
`tenure_days` fired an alert:

<!-- source: docs/examples/model-registry/run.sh#drift -->
```bash
lakana model drift list gold.churn_model --env dev --state fired --kind feature
```

<!-- output: model-registry#drift -->
```text
┏━━━━━━━┳━━━━━━━━━┳━━━━━━━━━━┳━━━━━━━━━┳━━━━━━━━━━━━━┳━━━━━━━━━┳━━━━━━━━━━┳━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━┓
┃ state ┃ version ┃ pointer  ┃ kind    ┃ column      ┃ segment ┃ value    ┃ alert                                                      ┃
┡━━━━━━━╇━━━━━━━━━╇━━━━━━━━━━╇━━━━━━━━━╇━━━━━━━━━━━━━╇━━━━━━━━━╇━━━━━━━━━━╇━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━┩
│ fired │ 3       │ champion │ feature │ tenure_days │         │ PSI 3.69 │ gold.churn_model version 3 (champion): feature tenure_days │
│       │         │          │         │             │         │          │ drifted from its training data: median 3,500, at training  │
│       │         │          │         │             │         │          │ 348; middle 80 % 690–6,210, at training 69.9–629 (PSI      │
│       │         │          │         │             │         │          │ 3.69, alerts from 0.20; run                                │
│       │         │          │         │             │         │          │ 49797ea3-f700-4885-88a7-b0a809ce5ce6, 11 Dec 10:40 UTC);   │
│       │         │          │         │             │         │          │ check what fills tenure_days upstream, or train a new      │
│       │         │          │         │             │         │          │ version on recent data and move the pointer to it          │
└───────┴─────────┴──────────┴─────────┴─────────────┴─────────┴──────────┴────────────────────────────────────────────────────────────┘
```

The scores moved with it: `--kind prediction` lists `churn_score` fired too, against the version's
first run. `lakana model version show` shows the same on the version's `drift` line: the worst state
of its latest scoring run. Leave out `--state` to see every result, `ok` ones included. Who may read
the results, how long they are kept and every value they can hold: [Model
drift](../reference/models.md#drift).

## Run an A/B test

Shadow scoring judges a challenger on the same rows; an A/B test judges what acting on it does.
A share of the customers is acted on with the challenger's scores, the rest with the champion's,
and when the outcomes are in, a table says each group's churn rate and how far apart they may be.
The groups come from a hash of each customer's key, so a customer stays in their group on every
run, and the test starts and ends with a commit and a deploy.

Train a new challenger first, version 4, as in [Train the challenger on its
own](#train-the-challenger-on-its-own). Then name it as a pointer again and put the test beside
the pointers, in the models section of the environment in `lakana.yaml`: `retention_jan` acts on
`challenger` for 10 % of the customers.

<!-- source: docs/examples/model-registry/ab/models.yaml -->
```yaml
    models:
      pointers:
        gold.churn_model: {champion: 3, challenger: 4}
      ab_tests:
        gold.churn_model: {name: retention_jan, split: {challenger: 10%}}
```

The scoring asset takes part with `split=`, the column that keys a customer. It scores the
customers of January's retention offer and appends each run's rows, so the scores of every run
stay. Both versions score every customer; `act` is true on the rows of the customer's group, and
the columns `ab_test` and `ab_group` say which test and group each row belongs to:

<!-- source: docs/examples/model-registry/ab/assets/gold/churn_offer_scores.py -->
```python
import polars as pl

import lakana
from lakana import asset


@asset(
    inputs={
        "model": lakana.model_input(
            "gold.churn_model", act="champion", shadow=["challenger"], split=["customer_id"]
        ),
        "rows": lakana.scoring_set(spine="gold.offer_customers", model="model", time="as_of"),
    },
    predictions=lakana.prediction_columns(),
    write="append",
    watermark="scored_at",
)
def churn_offer_scores(model: lakana.Model, rows: pl.DataFrame) -> pl.DataFrame:
    """Each customer's churn score for the retention offer, acted on by their A/B group."""
    x = rows.select(model.feature_names).to_numpy()
    return rows.select("customer_id", "as_of").with_columns(
        churn_score=pl.Series(model.model.predict_proba(x)[:, 1])
    )
```

<!-- source: docs/examples/model-registry/ab/assets/gold/offer_customers.sql -->
```sql
/* lakana
description: The customers of January's retention offer, on the day the offer goes out.
kind: fact
grain: One row per customer and offer day.
key: [customer_id, as_of]
time: as_of
*/
SELECT
  customer_id,
  DATE '2026-01-15' AS as_of
FROM silver.customers
```

The outcomes arrive later, as any data does: here the billing system's cancellations and pauses
land in bronze and are typed in silver. `gold.fact_churn_outcome` has a row for each customer who
cancelled (`churned` true) or paused (`churned` false). A customer who simply renewed has no row
at all. Its `time:` says when each event happened, which the outcome set needs:

<!-- source: docs/examples/model-registry/ab/assets/gold/fact_churn_outcome.sql -->
```sql
/* lakana
description: What each customer who cancelled or paused did, and when; a customer who renewed has no row.
kind: fact
grain: One row per customer and event.
key: [customer_id, happened_at]
time: happened_at
columns:
  churned: True when the customer cancelled, false when they paused.
*/
SELECT
  customer_id,
  event_time AS happened_at,
  event = 'cancelled' AS churned
FROM silver.subscription_events
```

The result asset joins each score to the outcome in the 30 days after the offer with
`lakana.outcome_set(...)`, and compares the groups with `lakana.compare_groups(...)`. Outcomes in
this example land at once, so `settle="0d"`; a row whose 30 days have not passed is `open` and is
counted, not compared. A customer with no event in the 30 days gets a known row with no value;
for a proportion `compare_groups` counts that as 0, did not churn. `unit="customer_id"` counts each
customer once, by their first scored row, however often the offer's scores run:

<!-- source: docs/examples/model-registry/ab/assets/gold/churn_ab_result.py -->
```python
import polars as pl

import lakana
from lakana import asset


@asset(
    inputs={
        "rows": lakana.outcome_set(
            spine="gold.churn_offer_scores",
            outcome="gold.fact_churn_outcome",
            within="30d",
            settle="0d",
            columns=["churned"],
            time="as_of",
        ),
    },
)
def churn_ab_result(rows: pl.DataFrame) -> pl.DataFrame:
    """The churn rate of each group of A/B test retention_jan, and the challenger's difference."""
    acted = rows.filter(pl.col("act") & (pl.col("ab_test") == "retention_jan"))
    return lakana.compare_groups(
        acted, outcome="outcome_churned", kind="proportion", unit="customer_id"
    )
```

Commit and deploy. The deploy sets the pointer, starts the test and says how many customers move.
It warns about the two scoring assets from before, which act on `champion` without `split=`: they
take no part in the test and score as they did.

<!-- source: docs/examples/model-registry/run.sh#ab-start -->
```bash
git add -A
git commit -qm "Start A/B test retention_jan: the challenger acts for 10% of customers"
lakana deploy --env dev
```

<!-- output: model-registry#ab-start -->
```text
Queued deploy a3585c10-b6ad-4b3e-820e-529db4f75570
Deployed churn in dev at 0ceeb525861324207c747aac31d59d1ece51fe3a
┏━━━━━━━━┳━━━━━━━━━━━━━━━━━━━━━━━━━━━━┓
┃ change ┃ table                      ┃
┡━━━━━━━━╇━━━━━━━━━━━━━━━━━━━━━━━━━━━━┩
│ added  │ bronze.subscription_events │
│ added  │ gold.churn_ab_result       │
│ added  │ gold.churn_offer_scores    │
│ added  │ gold.fact_churn_outcome    │
│ added  │ gold.offer_customers       │
│ added  │ silver.subscription_events │
└────────┴────────────────────────────┘
Checks:
  gold.churn_holdout: key_not_null (generated), key_unique (generated)
  gold.churn_spine: key_not_null (generated), key_unique (generated)
  gold.customer_features: key_not_null (generated), key_unique (generated)
  gold.fact_churn_outcome: key_not_null (generated), key_unique (generated)
  gold.offer_customers: key_not_null (generated), key_unique (generated)
  silver.customers: key_not_null (generated), key_unique (generated)
  silver.subscription_events: key_not_null (generated), key_unique (generated)
Model pointers:
  gold.churn_model challenger: set to 4
A/B tests:
  A/B test `retention_jan` of `gold.churn_model` starts: challenger 10%; about 10% of entities move from the act pointer to challenger.
warning: gold.churn_holdout_scores: input `model` acts on `champion` of `gold.churn_model`, where dev runs A/B test `retention_jan`; add split=[<key columns>] to take part.
warning: gold.churn_scores: input `model` acts on `champion` of `gold.churn_model`, where dev runs A/B test `retention_jan`; add split=[<key columns>] to take part.
Hint: run 'lakana run --env dev' to run what you just deployed.
```

Run the offer's scores, the outcomes and the result:

<!-- source: docs/examples/model-registry/run.sh#ab-run -->
```bash
lakana run --env dev --select gold.offer_customers --select gold.churn_offer_scores --select '*subscription_events' --select gold.fact_churn_outcome --select gold.churn_ab_result
```

Each customer has a row from each version, and is acted on with the version of their group:

<!-- source: docs/examples/model-registry/run.sh#ab-rows -->
```bash
lakana sql "SELECT ab_group, model_pointer, act, count(*) AS customers FROM gold.churn_offer_scores GROUP BY ALL ORDER BY ALL"
```

<!-- output: model-registry#ab-rows -->
```text
┏━━━━━━━━━━━━┳━━━━━━━━━━━━━━━┳━━━━━━━┳━━━━━━━━━━━┓
┃ ab_group   ┃ model_pointer ┃ act   ┃ customers ┃
┡━━━━━━━━━━━━╇━━━━━━━━━━━━━━━╇━━━━━━━╇━━━━━━━━━━━┩
│ challenger │ challenger    │ True  │ 199       │
│ challenger │ champion      │ False │ 199       │
│ champion   │ challenger    │ False │ 1801      │
│ champion   │ champion      │ True  │ 1801      │
└────────────┴───────────────┴───────┴───────────┘
4 rows
```

The run recorded the size of each group:

<!-- source: docs/examples/model-registry/run.sh#ab-show -->
```bash
lakana model ab-test show gold.churn_model retention_jan --env dev
```

<!-- output: model-registry#ab-show -->
```text
┌────────────────┬──────────────────────────────────────────┐
│ name           │ retention_jan                            │
│ status         │ running                                  │
│ arms           │ challenger 10%                           │
│ started_at     │ 2026-12-11T19:56:26Z                     │
│ started_commit │ 0ceeb525861324207c747aac31d59d1ece51fe3a │
│ started_by     │ admin                                    │
│ ended_at       │                                          │
└────────────────┴──────────────────────────────────────────┘
Group sizes of run a06b86ef-39c0-410d-9fe9-c66a05b32b3c, recorded 2026-12-11T19:56:34Z:
┏━━━━━━━━━━━━━━━━━━━━━━━━━┳━━━━━━━━━━━━┳━━━━━━━━━━┳━━━━━━┓
┃ table                   ┃ arm        ┃ entities ┃ rows ┃
┡━━━━━━━━━━━━━━━━━━━━━━━━━╇━━━━━━━━━━━━╇━━━━━━━━━━╇━━━━━━┩
│ gold.churn_offer_scores │ challenger │ 199      │ 199  │
│ gold.churn_offer_scores │ champion   │ 1801     │ 1801 │
└─────────────────────────┴────────────┴──────────┴──────┘
```

The result has a row per group: how many customers it compared, how many still wait for their
outcome, the churn rate and, for the challenger, the difference from the champion with its 95 %
interval. `state` is `too_few` while a group has fewer than 30 customers (or fewer than 5 of
either outcome), and then there is no interval:

<!-- source: docs/examples/model-registry/run.sh#ab-result -->
```bash
lakana sql "SELECT ab_group, rows, open, round(value, 3) AS churn_rate, round(difference, 3) AS difference, round(lower, 3) AS lower, round(upper, 3) AS upper, state FROM gold.churn_ab_result"
```

<!-- output: model-registry#ab-result -->
```text
┏━━━━━━━━━━━━┳━━━━━━┳━━━━━━┳━━━━━━━━━━━━┳━━━━━━━━━━━━┳━━━━━━━━┳━━━━━━━┳━━━━━━━┓
┃ ab_group   ┃ rows ┃ open ┃ churn_rate ┃ difference ┃ lower  ┃ upper ┃ state ┃
┡━━━━━━━━━━━━╇━━━━━━╇━━━━━━╇━━━━━━━━━━━━╇━━━━━━━━━━━━╇━━━━━━━━╇━━━━━━━╇━━━━━━━┩
│ champion   │ 1801 │ 0    │ 0.228      │            │        │       │ ok    │
│ challenger │ 199  │ 0    │ 0.226      │ -0.002     │ -0.058 │ 0.064 │ ok    │
└────────────┴──────┴──────┴────────────┴────────────┴────────┴───────┴───────┘
2 rows
```

Here the interval holds zero, and that is all it says: the data are consistent with a change in
the churn rate anywhere from 5.8 points lower to 6.4 points higher. That includes no change, and
also a change of about 6 points either way. With 199 customers in its group, this test
cannot tell a change of that size from none. A narrower interval needs more customers or a longer
test. (In this example the seeded outcomes do not depend on the group, so acting on the challenger
cannot change them.) `compare_groups` gives intervals, not a verdict: decide how long a test runs
before it starts, and decide when it has. Anyone can check a customer's group
in SQL with the expression from the reference: the customers whose bucket is below 1,000 are in
`challenger`'s group.

<!-- source: docs/examples/model-registry/run.sh#ab-sql -->
```bash
lakana sql "SELECT customer_id, ab_group, ('0x' || substr(sha256('lakana-ab-1' || chr(31) || 'gold.churn_model' || chr(31) || 'retention_jan' || chr(31) || CAST(customer_id AS VARCHAR)), 1, 16))::UBIGINT % 10000 AS bucket FROM gold.churn_offer_scores WHERE act ORDER BY customer_id LIMIT 5"
```

<!-- output: model-registry#ab-sql -->
```text
┏━━━━━━━━━━━━━┳━━━━━━━━━━━━┳━━━━━━━━┓
┃ customer_id ┃ ab_group   ┃ bucket ┃
┡━━━━━━━━━━━━━╇━━━━━━━━━━━━╇━━━━━━━━┩
│ C-0001      │ champion   │ 2206   │
│ C-0002      │ challenger │ 86     │
│ C-0003      │ champion   │ 3980   │
│ C-0004      │ champion   │ 6872   │
│ C-0005      │ champion   │ 9023   │
└─────────────┴────────────┴────────┘
5 rows
```

**End the test** by removing it from `lakana.yaml`, and deploy. The rows and the test's history
stay; the next runs act on the champion for everyone, with no group:

<!-- source: docs/examples/model-registry/run.sh#ab-end -->
```bash
git commit -qam "End A/B test retention_jan"
lakana deploy --env dev
lakana model ab-test list gold.churn_model --env dev --status ended
```

<!-- output: model-registry#ab-end -->
```text
Queued deploy e5346e8b-8718-49cc-b949-e6b73c06020e
Deployed churn in dev at e2c0be2c17beffb6cb36199774024c4ff7b4f18b
No changes to list. Most settings in lakana.yaml apply without being listed.
Checks:
  gold.churn_holdout: key_not_null (generated), key_unique (generated)
  gold.churn_spine: key_not_null (generated), key_unique (generated)
  gold.customer_features: key_not_null (generated), key_unique (generated)
  gold.fact_churn_outcome: key_not_null (generated), key_unique (generated)
  gold.offer_customers: key_not_null (generated), key_unique (generated)
  silver.customers: key_not_null (generated), key_unique (generated)
  silver.subscription_events: key_not_null (generated), key_unique (generated)
A/B tests:
  A/B test `retention_jan` of `gold.churn_model` ends: challenger 10%; about 10% of entities move from challenger back to the act pointer.
Hint: run 'lakana run --env dev' to run what you just deployed.
┏━━━━━━━━━━━━━━━┳━━━━━━━━┳━━━━━━━━━━━━━━━━┳━━━━━━━━━━━━━━━━━━━━━━┳━━━━━━━━━━━━━━━━━━━━━━┓
┃ name          ┃ status ┃ arms           ┃ started_at           ┃ ended_at             ┃
┡━━━━━━━━━━━━━━━╇━━━━━━━━╇━━━━━━━━━━━━━━━━╇━━━━━━━━━━━━━━━━━━━━━━╇━━━━━━━━━━━━━━━━━━━━━━┩
│ retention_jan │ ended  │ challenger 10% │ 2026-12-11T19:56:26Z │ 2026-12-11T19:56:54Z │
└───────────────┴────────┴────────────────┴──────────────────────┴──────────────────────┘
Not shown: started_by, started_commit. Use --output json to see them.
```

Deploying the test again under the same name resumes it with the same groups. Every rule of a
test, what the deploy refuses and what `compare_groups` returns: [A/B
tests](../reference/models.md#ab-tests).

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
