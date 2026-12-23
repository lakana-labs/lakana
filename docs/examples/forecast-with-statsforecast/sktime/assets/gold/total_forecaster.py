import polars as pl
from sktime.forecasting.naive import NaiveForecaster

import lakana
from lakana import asset


@asset(inputs={"sales": "silver.monthly_sales"}, output="model", keep_versions=12)
def total_forecaster(sales: pl.DataFrame) -> lakana.Model:
    """The monthly sales of all shops together: each month as in the year before."""
    total = sales.group_by("month").agg(pl.col("sales").sum()).sort("month")
    history = total.to_pandas().set_index("month")["sales"].to_period("M")
    return lakana.Model(NaiveForecaster(sp=12).fit(history), params={"sp": 12})
