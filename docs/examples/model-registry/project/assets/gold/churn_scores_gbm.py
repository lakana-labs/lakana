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
