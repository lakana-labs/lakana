import polars as pl

import lakana
from lakana import asset


@asset(
    inputs={
        "rows": lakana.outcome_set(
            spine="gold.churn_offer_scores",
            outcome="gold.fact_churn_outcome",
            within="30d",
            settle="0d",
            columns=["churned"],
            time="as_of",
        ),
    },
)
def churn_ab_result(rows: pl.DataFrame) -> pl.DataFrame:
    """The churn rate of each group of A/B test retention_april, and the challenger's difference."""
    acted = rows.filter(pl.col("act") & (pl.col("ab_test") == "retention_april"))
    return lakana.compare_groups(
        acted, outcome="outcome_churned", kind="proportion", unit="customer_id"
    )
