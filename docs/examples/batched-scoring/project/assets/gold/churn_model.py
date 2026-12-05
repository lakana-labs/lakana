"""A small churn model: each segment's average monthly spend, learnt one batch at a time."""

import json
from pathlib import Path

import polars as pl

import lakana
from lakana import asset


@asset(
    inputs={"customers": lakana.batched("silver.customers", rows=1_000)},
    output="artifact",
)
def churn_model(customers) -> Path:
    """Add up each segment's spend batch by batch; store the averages as the model."""
    spend: dict[int, float] = {}
    counted: dict[int, int] = {}
    for batch in customers:
        totals = batch.group_by("segment").agg(
            pl.col("monthly_spend").sum().alias("spend"), pl.len().alias("customers")
        )
        for segment, total, number in totals.iter_rows():
            spend[segment] = spend.get(segment, 0.0) + total
            counted[segment] = counted.get(segment, 0) + number
    averages = {str(segment): spend[segment] / counted[segment] for segment in spend}
    path = lakana.output_dir() / "model.json"
    path.write_text(json.dumps(averages))
    return path
