"""Real statsforecast and sktime models: stored, and loaded by a process that never saw them.

Needs the dependency group `forecasting`, and is skipped without it; no service. A child process
loads every model once, so the libraries are imported twice in all. `docs/agent/model-types.md`
says which types are left out and why: a model that holds one is refused by name, and stored once
the project trusts it.
"""

from __future__ import annotations

import importlib
import inspect
import json
import os
import subprocess  # nosec B404 -- runs this Python on a script of this file
import sys
import warnings
from collections.abc import Callable
from datetime import timedelta, timezone
from pathlib import Path
from pydoc import locate
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from scripts.test_support.model_libraries import needs

from lakana._model_formats import FORECAST_TYPES, choose_format, load_model, save_model

np = needs("numpy", "forecasting")
pd = needs("pandas", "forecasting")
statsforecast = needs("statsforecast", "forecasting")
naive = needs("sktime.forecasting.naive", "forecasting")
LinearRegression = needs("sklearn.linear_model", "forecasting").LinearRegression

pytestmark = pytest.mark.integration

MONTHS = 60
HORIZON = 6

_SKTIME_STATSMODELS = {
    "numpy.dtype",
    "pandas._libs.tslibs.period.Period",
    "scipy.optimize._lbfgsb_py.LbfgsInvHessProduct",
    "scipy.optimize._optimize.OptimizeResult",
    "statsmodels.base.data.PandasData",
    "statsmodels.tsa.holtwinters.model.ExponentialSmoothing",
    "statsmodels.tsa.holtwinters.results.HoltWintersResults",
    "statsmodels.tsa.holtwinters.results.HoltWintersResultsWrapper",
}
_HORIZON = "sktime.forecasting.base._fh.ForecastingHorizon"
_TREND = "sktime.forecasting.trend._polynomial_trend_forecaster.PolynomialTrendForecaster"
_STATE_SPACE = "statsmodels.tsa.statespace"
_UCM = {
    "statsforecast.ucm.UCM",
    "statsmodels.base.data.ModelData",
    "statsmodels.base.model.LikelihoodModelResults",
    "statsmodels.tools.tools.Bunch",
    f"{_STATE_SPACE}.initialization.Initialization",
    f"{_STATE_SPACE}.kalman_smoother.SmootherResults",
    f"{_STATE_SPACE}.simulation_smoother.SimulationSmoothResults",
    f"{_STATE_SPACE}.simulation_smoother.SimulationSmoother",
    f"{_STATE_SPACE}.structural.UnobservedComponents",
    f"{_STATE_SPACE}.structural.UnobservedComponentsResults",
    f"{_STATE_SPACE}.structural.UnobservedComponentsResultsWrapper",
    "types.SimpleNamespace",
    *(
        f"{_STATE_SPACE}.{module}.{letter}{name}"
        for letter in "sdcz"
        for module, name in (
            ("_initialization", "Initialization"),
            ("_kalman_filter", "KalmanFilter"),
            ("_kalman_smoother", "KalmanSmoother"),
            ("_representation", "Statespace"),
            ("_simulation_smoother", "SimulationSmoother"),
        )
    ),
}
LEFT_OUT: dict[str, set[str]] = {
    "AutoARIMA": {"statsforecast.models.AutoARIMA"},
    "AutoETS": {"statsforecast.models.AutoETS"},
    "AutoTheta": {"statsforecast.models.AutoTheta"},
    "AutoCES": {"statsforecast.models.AutoCES"},
    "MSTL": {"statsforecast.models.AutoETS", "statsforecast.models.MSTL"},
    "SeasonalNaive": set(),
    "UCM": _UCM,
    "naive": {_HORIZON, "sktime.forecasting.naive._naive.NaiveForecaster"},
    "trend": {_HORIZON, _TREND},
    "smoothing": {
        _HORIZON,
        "sktime.forecasting.exp_smoothing.ExponentialSmoothing",
        *_SKTIME_STATSMODELS,
    },
    "theta": {
        _HORIZON,
        "sktime.forecasting.theta.ThetaForecaster",
        "sktime.transformations.detrend._deseasonalize.Deseasonalizer",
        *_SKTIME_STATSMODELS,
    },
    "reduction": {
        _HORIZON,
        "sktime.forecasting.compose._reduce.RecursiveTabularRegressionForecaster",
    },
    "pipeline": {
        _HORIZON,
        _TREND,
        "sktime.forecasting.compose._pipeline.TransformedTargetForecaster",
        "sktime.transformations.detrend._deseasonalize.Deseasonalizer",
    },
}
"""Each model of the trial, with the types a project must trust to store it."""

CHILD = """
import json, sys
from pathlib import Path
from lakana._model_formats import load_model
from test_forecasting_formats_integration import forecast

found = {}
for name, trusted in json.loads(sys.argv[2]).items():
    model = load_model(Path(sys.argv[1]) / name / "model.skops-arrow.zip", "gold.m", 1,
        "skops-arrow", model_class=None, skops_trusted=trusted, allow_pickle=False)
    found[name] = forecast(model)
print(json.dumps(found))
"""


def forecast(model: Any) -> list[list[float]]:  # ruff: ignore[any-type]
    """Forecast the next months.

    Parameters
    ----------
    model
        A fitted model of either library.

    Returns
    -------
    list of list of float
        One row for each month and series.
    """
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        if type(model).__module__.startswith("statsforecast."):
            return model.predict(h=HORIZON).select_dtypes("number").to_numpy(float).tolist()
        return np.asarray(model.predict(fh=range(1, HORIZON + 1)), float).reshape(-1, 1).tolist()


def _fitted() -> dict[str, object]:
    """Fit the models of the trial on five years of monthly figures.

    Returns
    -------
    dict
        Each model by its name in `LEFT_OUT`.
    """
    models = importlib.import_module("statsforecast.models")
    compose = importlib.import_module("sktime.forecasting.compose")
    smoothing = importlib.import_module("sktime.forecasting.exp_smoothing")
    theta = importlib.import_module("sktime.forecasting.theta")
    trend = importlib.import_module("sktime.forecasting.trend")
    detrend = importlib.import_module("sktime.transformations.series.detrend")

    month = np.arange(MONTHS)
    noise = np.random.default_rng(0).normal(0, 1, MONTHS)
    sales = 100 + month * 0.5 + 10 * np.sin(month * 2 * np.pi / 12) + noise
    dates = pd.date_range("2019-01-01", periods=MONTHS, freq="MS")
    shops = pd.DataFrame(
        {
            "unique_id": np.repeat(["a", "b"], MONTHS),
            "ds": np.tile(dates, 2),
            "y": np.r_[sales, sales * 2],
        }
    )
    fitted: dict[str, object] = {}
    made = {"UCM": models.UCM(level="local level")}
    for name in ("AutoARIMA", "AutoETS", "AutoTheta", "AutoCES", "MSTL", "SeasonalNaive"):
        made[name] = getattr(models, name)(season_length=12)
    for name, model in made.items():
        fitted[name] = statsforecast.StatsForecast(models=[model], freq="MS").fit(shops)
    series = pd.Series(sales, index=pd.PeriodIndex(dates, freq="M"), name="sales")
    forecasters: dict[str, Callable[[], Any]] = {
        "naive": lambda: naive.NaiveForecaster(sp=12),
        "trend": lambda: trend.PolynomialTrendForecaster(degree=1),
        "smoothing": lambda: smoothing.ExponentialSmoothing(trend="add", seasonal="add", sp=12),
        "theta": lambda: theta.ThetaForecaster(sp=12),
        "reduction": lambda: compose.make_reduction(LinearRegression(), window_length=12),
        "pipeline": lambda: compose.TransformedTargetForecaster(
            [
                ("season", detrend.Deseasonalizer(sp=12)),
                ("trend", trend.PolynomialTrendForecaster()),
            ]
        ),
    }
    for name, make in forecasters.items():
        fitted[name] = make().fit(series, fh=range(1, HORIZON + 1))
    return fitted


@pytest.fixture(scope="module")
def fitted() -> dict[str, object]:
    """Fit every model once.

    Returns
    -------
    dict
        Each model by its name.
    """
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        return _fitted()


@pytest.fixture(scope="module")
def reloaded(
    fitted: dict[str, object], tmp_path_factory: pytest.TempPathFactory
) -> dict[str, list[list[float]]]:
    """Store every model as a project that trusts its types, and forecast in a new process.

    Parameters
    ----------
    fitted
        The models.
    tmp_path_factory
        Pytest's factory of directories.

    Returns
    -------
    dict
        What each loaded model forecasts.
    """
    directory = tmp_path_factory.mktemp("models")
    for name, model in fitted.items():
        (directory / name).mkdir()
        save_model(model, "skops-arrow", directory / name, skops_trusted=sorted(LEFT_OUT[name]))
    trusted = {name: sorted(types) for name, types in LEFT_OUT.items()}
    done = subprocess.run(  # nosec B603 -- this Python, on a script of this file
        [sys.executable, "-c", CHILD, str(directory), json.dumps(trusted)],
        cwd=Path(__file__).parent,
        env={**os.environ, "PYTHONPATH": str(Path(__file__).parents[3])},
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout.splitlines()[-1])


@pytest.mark.parametrize("name", LEFT_OUT)
def test_a_real_forecaster_forecasts_the_same_once_loaded(
    fitted: dict[str, object],
    reloaded: dict[str, list[list[float]]],
    tmp_path: Path,
    name: str,
) -> None:
    """The refusal names every type to trust, no more; with those trusted the model comes back."""
    assert choose_format(fitted[name]) == "skops-arrow"
    if LEFT_OUT[name]:
        with pytest.raises(ValueError) as refused:
            save_model(fitted[name], "skops-arrow", tmp_path, skops_trusted=())
        named = str(refused.value).split("only when trusted: ")[1].split(". If you trust")[0]
        assert set(named.split(", ")) == LEFT_OUT[name]
    np.testing.assert_allclose(reloaded[name], forecast(fitted[name]), rtol=0, atol=1e-9)


def test_every_trusted_name_is_a_class_of_the_pinned_libraries() -> None:
    """A name that a new version moved would refuse the models that hold the type."""
    assert [name for name in sorted(FORECAST_TYPES) if not inspect.isclass(locate(name))] == []


def _dated(model: Any) -> Any:  # ruff: ignore[any-type]
    """Forecast with an sktime model.

    Parameters
    ----------
    model
        The model.

    Returns
    -------
    pandas.DataFrame
        The forecast, with its dates in the column ``ds``.
    """
    return model.predict().rename_axis("ds").reset_index()


@pytest.mark.parametrize(
    "zone",
    ["UTC", ZoneInfo("Europe/Berlin"), timezone(timedelta(hours=2))],
    ids=["utc", "zoneinfo", "offset"],
)
def test_a_forecaster_trained_on_zoned_dates_forecasts_the_same_dates(
    tmp_path: Path,
    zone: Any,  # ruff: ignore[any-type]
) -> None:
    dates = pd.date_range("2024-01-01", periods=90, freq="D", tz=zone)
    sales = np.arange(90.0)
    models = importlib.import_module("statsforecast.models")
    shop = statsforecast.StatsForecast(models=[models.SeasonalNaive(7)], freq="D").fit(
        pd.DataFrame({"unique_id": "a", "ds": dates, "y": sales})
    )
    series = pd.Series(sales, index=dates, name="sales")
    forecaster = naive.NaiveForecaster(sp=7).fit(series, fh=range(1, HORIZON + 1))
    for model, trusted, predict in (
        (shop, set(), lambda back: back.predict(h=HORIZON)),
        (
            forecaster,
            LEFT_OUT["naive"],
            lambda back: back.predict().rename_axis("ds").reset_index(),
        ),
    ):
        directory = tmp_path / type(model).__name__
        directory.mkdir()
        save_model(model, "skops-arrow", directory, skops_trusted=sorted(trusted))
        back = load_model(
            directory / "model.skops-arrow.zip",
            "gold.m",
            1,
            "skops-arrow",
            model_class=None,
            skops_trusted=sorted(trusted),
            allow_pickle=False,
        )
        found, expected = predict(back), predict(model)
        assert [date.isoformat() for date in found["ds"]] == [
            date.isoformat() for date in expected["ds"]
        ]
        assert found.drop(columns="ds").equals(expected.drop(columns="ds"))
