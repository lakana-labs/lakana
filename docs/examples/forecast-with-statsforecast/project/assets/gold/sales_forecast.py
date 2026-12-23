import polars as pl

import lakana
from lakana import asset


@asset(
    inputs={"model": "gold.sales_forecaster"},
    kind="fact",
    grain="One row per shop and month to come.",
    key=["shop_id", "month"],
)
def sales_forecast(model: lakana.Model) -> pl.DataFrame:
    """Each shop's sales in the next six months, with the range that should hold 80 % of the time."""
    forecast = pl.from_pandas(model.model.predict(h=6, level=[80]))
    return forecast.select(
        shop_id="unique_id",
        month=pl.col("ds").cast(pl.Date),
        sales=pl.col("AutoETS").round(),
        low=pl.col("AutoETS-lo-80").round(),
        high=pl.col("AutoETS-hi-80").round(),
        model_version=pl.lit(model.version),
    )
