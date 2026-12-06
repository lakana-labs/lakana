import polars as pl

import lakana
from lakana import asset


@asset(
    inputs={
        "model": "gold.churn_model_xgb",
        "rows": lakana.scoring_set(spine="silver.customers", model="model"),
    }
)
def churn_scores_xgb(model: lakana.Model, rows: pl.DataFrame) -> pl.DataFrame:
    """Each customer's churn score by the XGBoost model, which loads as its own class."""
    x = rows.select(model.feature_names).to_numpy()
    return rows.select("customer_id").with_columns(
        churn_score=pl.Series(model.model.predict_proba(x)[:, 1])
    )
