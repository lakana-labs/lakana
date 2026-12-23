import polars as pl
from statsforecast import StatsForecast
from statsforecast.models import AutoETS

import lakana
from lakana import asset


@asset(inputs={"sales": "silver.monthly_sales"}, output="model", keep_versions=12)
def sales_forecaster(sales: pl.DataFrame) -> lakana.Model:
    """Each shop's monthly sales, as a trend and a yearly pattern."""
    history = sales.select(unique_id="shop_id", ds="month", y="sales").sort("unique_id", "ds")
    model = StatsForecast(models=[AutoETS(season_length=12)], freq="MS")
    model.fit(history.to_pandas())
    return lakana.Model(model, params={"season_length": 12})
