"""The churn risk of every customer, scored one batch at a time."""

import json
from pathlib import Path

import polars as pl

import lakana
from lakana import asset


@asset(
    inputs={
        "customers": lakana.batched("silver.customers", rows=1_000),
        "model": "gold.churn_model",
    }
)
def churn_scores(customers, model: Path):
    """Compare each customer's spend with their segment's average; yield one batch at a time."""
    averages = {int(segment): value for segment, value in json.loads(model.read_text()).items()}
    for batch in customers:
        print(f"scoring {batch.height} customers")
        average = pl.col("segment").replace_strict(averages, return_dtype=pl.Float64)
        yield batch.select(
            "customer_id",
            churn_risk=(1 - pl.col("monthly_spend") / average).clip(0, 1).round(3),
        )
