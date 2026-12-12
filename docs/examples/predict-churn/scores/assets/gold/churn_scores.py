import polars as pl

import lakana
from lakana import asset


@asset(
    inputs={
        "model": lakana.model_input("gold.churn_model", act="champion"),
        "rows": lakana.scoring_set(spine="silver.customers", model="model"),
    },
    predictions=lakana.prediction_columns(),
)
def churn_scores(model: lakana.Model, rows: pl.DataFrame) -> pl.DataFrame:
    """Each customer's chance to place no order in the next 30 days, by the champion."""
    x = rows.select(model.feature_names).to_numpy()
    return rows.select("customer_id").with_columns(
        churn_score=pl.Series(model.model.predict_proba(x)[:, 1])
    )
