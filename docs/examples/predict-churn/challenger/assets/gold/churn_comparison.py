import polars as pl

import lakana
from lakana import asset


@asset(inputs={"scores": "gold.churn_holdout_scores"})
def churn_comparison(scores: pl.DataFrame) -> pl.DataFrame:
    """The champion's and the challenger's metrics on the same held-out customers."""
    return lakana.compare(
        scores,
        label="churned",
        prediction="churn_score",
        by=["model_version", "model_pointer"],
        task="classification",
    )
