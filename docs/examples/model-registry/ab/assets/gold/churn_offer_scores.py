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
