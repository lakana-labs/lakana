import polars as pl
from sklearn.linear_model import LogisticRegression
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import PolynomialFeatures, StandardScaler

import lakana
from lakana import asset

FEATURES = ["revenue_90d", "orders_90d", "plan_price"]
CLASS_WEIGHT = "balanced"
DEGREE = 3


@asset(
    inputs={
        "train": lakana.training_set(
            spine="gold.churn_spine",
            features=["gold.customer_activity", "gold.customer_plan"],
        )
    },
    output="model",
    keep_versions=5,
)
def churn_model(train: pl.DataFrame) -> lakana.Model:
    """Who is likely to place no order in the next 30 days."""
    held_out = pl.col("customer_id").str.ends_with("0")
    fit, holdout = train.filter(~held_out), train.filter(held_out)
    model = make_pipeline(
        StandardScaler(),
        PolynomialFeatures(degree=DEGREE),
        StandardScaler(),
        LogisticRegression(class_weight=CLASS_WEIGHT, max_iter=1000),
    )
    model.fit(fit.select(FEATURES).to_numpy(), fit["churned"].to_numpy())
    scores = model.predict_proba(holdout.select(FEATURES).to_numpy())[:, 1]
    lakana.log_metrics(lakana.evaluate(holdout["churned"], scores, task="classification"))
    params = {"class_weight": CLASS_WEIGHT, "degree": DEGREE}
    return lakana.Model(model, params=params, features=FEATURES)
