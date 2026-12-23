# Forecast with statsforecast

After this guide you have a project with two Python assets: one trains a forecasting model on the
monthly sales of every shop and stores it as a model version, and one loads that model and writes
the next six months of every shop into a table. Use it when a table holds a number per month, week
or day and you want to know how it goes on.

[statsforecast](https://nixtlaverse.nixtla.io/statsforecast/) is a Python library of statistical
forecasting models. Lakana stores its models without pickle: it loads only the types it trusts, and
step 2 is about which those are. The last section does the same with
[sktime](https://www.sktime.net/), another forecasting library. The example on this page is in
`docs/examples/forecast-with-statsforecast`, and is tested.

You need a project that deploys ([Projects and deploys](projects.md)). The example starts from an
empty one: `lakana init sales --no-sample`, then `git init` in the new directory.

## 1. Add the libraries

Lakana brings no model library. List statsforecast in the project's `pyproject.toml`, next to
`lakana[assets]`, with pandas, which it trains on, and skops, which stores the model:

<!-- source: docs/examples/forecast-with-statsforecast/project/pyproject.toml -->
```toml
[project]
name = "sales"
version = "0.1.0"
requires-python = ">=3.11"
dependencies = [
  "lakana[assets]==<version>",
  "statsforecast>=2.1,<2.2",
  "pandas>=2.3,<2.4",
  "skops>=0.16,<1",
]
```

`<version>` is the version of your Lakana instance, as `lakana init` wrote it. Keep the ranges of
statsforecast and pandas: they are versions that Lakana's list of trusted types was reviewed for,
which matters in the next step.

## 2. Say which model type you trust

Lakana loads a stored model only when it trusts every Python type in the file. By itself it trusts
only types that were reviewed, and `AutoETS`, the model of this guide, is not one of them. So name
it in `lakana.yaml`, before the first training run:

<!-- source: docs/examples/forecast-with-statsforecast/run.sh#trust -->
```bash
cat >> lakana.yaml <<'YAML'
models:
  skops_trusted: [statsforecast.models.AutoETS]
YAML
```

If `lakana.yaml` already has a `models:` key, add the line under it instead. For a type you list,
Lakana relies on whoever stored the file, as it would for pickle. So list it only if you trust
everyone who may write the model, here `gold.sales_forecaster`.

Without the setting the training run fails, stores nothing, and its message names what to list:
`the model holds types that skops loads only when trusted: statsforecast.models.AutoETS. If you
trust them, add them to models.skops_trusted in lakana.yaml and deploy; ...`. For another model,
such as `AutoARIMA`, check the names in that message, then add those you trust.

## 3. Bring the history into one table

The model learns from one row per shop and month. The example makes up four years of sales for 20
shops:

<!-- source: docs/examples/forecast-with-statsforecast/project/assets/silver/monthly_sales.sql -->
```sql
/* lakana
description: What each shop sold in each month from April 2022 to March 2026; generated for the example.
grain: One row per shop and month.
key: [shop_id, month]
columns:
  month: The first day of the month.
  sales: What the shop sold in that month, in euros.
*/
SELECT
  'S-' || lpad(CAST(shop AS VARCHAR), 2, '0') AS shop_id,
  CAST(DATE '2022-04-01' + to_months(CAST(n AS INTEGER)) AS DATE) AS month,
  CAST(
    round((5000 + 400 * shop + 25 * n) * (1 + 0.2 * sin(n * pi() / 6)) + (shop * 37 + n * 53) % 170)
    AS DOUBLE
  ) AS sales
FROM range(1, 21) AS shops(shop), range(0, 48) AS months(n)
```

Two things to check in your own data, because statsforecast does not:

- **Leave out the month that is not over yet.** Its low number would look like a fall in sales.
- **Fill missing months.** The library takes the rows of a shop as consecutive months, so a gap
  shifts the yearly pattern. Write a row with 0, or with your best estimate.

## 4. Train the model

`assets/gold/sales_forecaster.py` declares `output="model"` and returns the trained model in
`lakana.Model`. Each run stores the next version:

<!-- source: docs/examples/forecast-with-statsforecast/project/assets/gold/sales_forecaster.py -->
```python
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
```

- statsforecast wants three columns with fixed names: `unique_id` (which series), `ds` (the date)
  and `y` (the number).
- `AutoETS` fits one model per shop. `season_length=12` says that a pattern repeats every 12 rows,
  and `freq="MS"` that the rows are months, dated on their first day.
- `.to_pandas()` is needed: a model trained on a Polars table holds more types, which you would
  have to list too.

## 5. Write the forecast

`assets/gold/sales_forecast.py` names the model as its input and gets it loaded. It reads no table,
because the model carries the history it goes on from:

<!-- source: docs/examples/forecast-with-statsforecast/project/assets/gold/sales_forecast.py -->
```python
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
```

`h=6` is the number of months to forecast. `level=[80]` adds a low and a high value: the model
expects the real number between them eight times out of ten. The names of the forecast's columns
start with the model's class, here `AutoETS`.

## 6. Lock, deploy and run

<!-- source: docs/examples/forecast-with-statsforecast/run.sh#deploy -->
```bash
uv lock
git add -A
git commit -qm "Forecast each shop's sales"
lakana repo add sales --kind local --url "$PWD"
lakana deploy --env dev
```

Leave out `lakana repo add` when your project is already registered. Then run it:

<!-- source: docs/examples/forecast-with-statsforecast/run.sh#run -->
```bash
lakana run --env dev
```

The run trains first and forecasts second, with the version it has just stored. The first run also
builds the project's Python environment, which takes longer.

<!-- source: docs/examples/forecast-with-statsforecast/run.sh#forecast -->
```bash
lakana sql "SELECT * FROM gold.sales_forecast WHERE shop_id = 'S-01' ORDER BY month LIMIT 3" --env dev
```

<!-- output: forecast-with-statsforecast#forecast -->
```text
┏━━━━━━━━━┳━━━━━━━━━━━━┳━━━━━━━━┳━━━━━━━━┳━━━━━━━━┳━━━━━━━━━━━━━━━┓
┃ shop_id ┃ month      ┃ sales  ┃ low    ┃ high   ┃ model_version ┃
┡━━━━━━━━━╇━━━━━━━━━━━━╇━━━━━━━━╇━━━━━━━━╇━━━━━━━━╇━━━━━━━━━━━━━━━┩
│ S-01    │ 2026-04-01 │ 6704.0 │ 6616.0 │ 6792.0 │ 1             │
│ S-01    │ 2026-05-01 │ 7358.0 │ 7270.0 │ 7446.0 │ 1             │
│ S-01    │ 2026-06-01 │ 7890.0 │ 7802.0 │ 7978.0 │ 1             │
└─────────┴────────────┴────────┴────────┴────────┴───────────────┘
3 rows
```

The history ends in March 2026, so the forecast starts in April. **A forecast starts after the last
month the model was trained on**, not after today: when a new month of sales has arrived, run the
whole project again, not the forecast alone. Each run replaces the table with the newest forecast.
To do that every month, [run a job on a schedule](run-a-job-on-a-schedule.md).

## What is stored, and who can see it

<!-- source: docs/examples/forecast-with-statsforecast/run.sh#version -->
```bash
lakana model version show gold.sales_forecaster --env dev
```

<!-- output: forecast-with-statsforecast#version -->
```text
┌───────────────┬──────────────────────────────────────────┐
│ version       │ 1                                        │
│ created_at    │ 2026-12-23T10:41:16.666573Z              │
│ format        │ skops-arrow                              │
│ runs_code     │ False                                    │
│ library       │ statsforecast 2.1.1                      │
│ model_class   │ statsforecast.core.StatsForecast         │
│ features      │                                          │
│ training_sets │                                          │
│ params        │ season_length=12                         │
│ metrics       │                                          │
│ restricted    │                                          │
│ drift         │ not scored yet                           │
│ commit_sha    │ fca98df46938ff6a12122aef582ce37c9fbe45ac │
│ run_id        │ 497e1084-ead1-4564-832f-f9e19d41650f     │
│ deleted_at    │                                          │
└───────────────┴──────────────────────────────────────────┘
```

`skops-arrow` is Lakana's format for forecasting models, and `runs_code` is `False` because loading
it runs no code from the file, as long as you can trust the types you listed. `features` and `training_sets` are empty: this model learns from the
past values alone, not from feature columns. `drift` stays at `not scored yet` although the model has
made a forecast: Lakana watches the drift of feature and prediction columns, and this example has
neither.

!!! warning "Whoever may read the model can read its past values"
    A forecasting model keeps the numbers it was trained on, here every shop's sales for four
    years. A person or service with `READ_TABLE` on `gold.sales_forecaster` can read them all, also
    those that a [row filter](filter-rows.md) or a [column mask](mask-a-column.md) hides from them
    in `silver.monthly_sales`. Give people the forecast table, and the model only to those who may
    see the history.

## Forecast with sktime

An sktime model is stored and loaded the same way. Add the library:

<!-- source: docs/examples/forecast-with-statsforecast/run.sh#sktime-add -->
```bash
uv add --no-sync "sktime>=1.3,<1.4"
```

Its models hold types that Lakana does not trust by itself either, so `models:` in `lakana.yaml`
becomes:

<!-- source: docs/examples/forecast-with-statsforecast/sktime/models.yaml -->
```yaml
models:
  skops_trusted:
    - statsforecast.models.AutoETS
    - sktime.forecasting.naive._naive.NaiveForecaster
    - sktime.forecasting.base._fh.ForecastingHorizon
```

This model takes the sales of all shops together and expects each month to be as it was a year
before. It is a simple forecast to compare a better one with:

<!-- source: docs/examples/forecast-with-statsforecast/sktime/assets/gold/total_forecaster.py -->
```python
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
```

`.to_period("M")` tells sktime that the rows are months. With plain dates the training succeeds, but
the forecast fails with `You must pass a freq argument as current index has none`.

<!-- source: docs/examples/forecast-with-statsforecast/sktime/assets/gold/total_forecast.py -->
```python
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
```

Commit, deploy and run the two new assets with the table they read:

<!-- source: docs/examples/forecast-with-statsforecast/run.sh#sktime-run -->
```bash
git add -A
git commit -qm "Forecast all shops together"
lakana deploy --env dev
lakana run --env dev --select gold.total_forecast --upstream
```

<!-- source: docs/examples/forecast-with-statsforecast/run.sh#sktime-forecast -->
```bash
lakana sql "SELECT * FROM gold.total_forecast ORDER BY month LIMIT 3" --env dev
```

<!-- output: forecast-with-statsforecast#sktime-forecast -->
```text
┏━━━━━━━━━━━━┳━━━━━━━━━━┓
┃ month      ┃ sales    ┃
┡━━━━━━━━━━━━╇━━━━━━━━━━┩
│ 2026-04-01 │ 203730.0 │
│ 2026-05-01 │ 224510.0 │
│ 2026-06-01 │ 239801.0 │
└────────────┴──────────┘
3 rows
```

## When it does not work

- **`the model holds types that skops loads only when trusted: ...`** The model holds a type that is
  not in `models.skops_trusted`. If the message names a type of a project you know and your own
  project trains the model, add it, commit and deploy. When another project loads the model, its
  `lakana.yaml` needs the same names; add them there only if that project trusts everyone who can
  store a version of the model.
- **The message also says `Lakana trusts ... by itself only with ...`.** The project locked a
  version of statsforecast or pandas that was not reviewed. Go back to the ranges of step 1 and run
  `uv lock`.
- **The forecast starts too early.** The model was trained before the newest month arrived, or that
  shop has no row for it. Load the data, then run the whole project.

Every format, message and limit is in [Models](../reference/models.md#storing-a-version). To watch
versions and choose which one scores, see [Train a model and score with its
features](train-and-score-a-model.md).
