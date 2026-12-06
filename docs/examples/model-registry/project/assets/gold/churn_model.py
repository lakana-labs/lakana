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
