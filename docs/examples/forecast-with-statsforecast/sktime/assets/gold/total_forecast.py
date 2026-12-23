import polars as pl

import lakana
from lakana import asset


@asset(inputs={"model": "gold.total_forecaster"})
def total_forecast(model: lakana.Model) -> pl.DataFrame:
    """The sales of all shops together in the next six months."""
    forecast = model.model.predict(fh=[1, 2, 3, 4, 5, 6])
    return pl.DataFrame(
        {"month": forecast.index.to_timestamp(), "sales": forecast.to_numpy()}
    ).with_columns(pl.col("month").cast(pl.Date))
