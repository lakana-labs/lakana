import polars as pl

import lakana
from lakana import asset


@asset(
    inputs={
        "train": lakana.training_set(
            spine="gold.churn_spine",
            features=["gold.customer_activity", "gold.customer_plan"],
        )
    }
)
def churn_training_rows(train: pl.DataFrame) -> pl.DataFrame:
    """The rows the churn model learns from, written as a table to look at."""
    return train
