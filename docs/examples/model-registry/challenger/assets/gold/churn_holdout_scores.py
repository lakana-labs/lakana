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
