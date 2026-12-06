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
