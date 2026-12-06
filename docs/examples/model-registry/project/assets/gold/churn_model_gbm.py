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
