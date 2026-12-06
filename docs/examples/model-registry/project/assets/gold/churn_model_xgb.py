import polars as pl
import xgboost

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
def churn_model_xgb(train: pl.DataFrame) -> lakana.Model:
    """The churn model as XGBoost trees, stored in XGBoost's own JSON format."""
    model = xgboost.XGBClassifier(n_estimators=20, max_depth=3)
    model.fit(train.select(FEATURES).to_numpy(), train["churned"].to_numpy())
    return lakana.Model(model, params={"n_estimators": 20, "max_depth": 3}, features=FEATURES)
