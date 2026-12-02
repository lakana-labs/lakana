"""The frame a churn model trains on: each moment of the spine with what was known then."""

import polars as pl

import lakana
from lakana import asset


@asset(
    inputs={
        "train": lakana.training_set(spine="gold.churn_spine", features=["gold.customer_revenue"])
    }
)
def churn_training_frame(train: pl.DataFrame) -> pl.DataFrame:
    """Write the training set as it arrives, to show what a model would learn from."""
    return train
