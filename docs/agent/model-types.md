# Types a stored forecaster may hold

A model stored as `skops-arrow` is loaded without the project naming its types only when each of
them is in `FORECAST_TYPES` (`packages/lakana/src/lakana/_model_formats.py`) or trusted by skops
itself. This page holds the review behind that list. A type outside it is refused by name, and a
project that trusts it adds it to `models.skops_trusted`.

## When a type may be trusted

A model file may be crafted: every attribute of every object in it is whatever its writer chose.
A scoring asset gets the loaded model and may call anything on it, so the rules cover **every
method**, `update` and `fit` included, not only `predict` and `forecast`. A type enters the list
only when all four hold for any such attributes:

1. its `__new__` and `__setstate__` (or the plain update of its `__dict__`) run nothing that comes
   from the state;
2. no method imports, evaluates, opens a path or runs a command named by an attribute, itself or
   through what it calls;
3. an attribute it calls can only be a type or function that is itself trusted;
4. it reads or writes no file or address, other than one the caller passes.

A type that does not check what it takes from its state is not trusted. This page says no more
than that: how a type of another project can be misused is for that project, never for a public
page, a pull request or a commit message.

The review holds for one way of storing each type, because skops trusts a name for every way: an
object whose attributes are set (`ObjectNode`), a class called with arguments
(`ConstructorFromReduceNode`), a class kept as a value (`TypeNode`) or a named tuple
(`TupleNode`). `_FORECAST_LOADERS` names the reviewed way, and a file that uses another is refused.
So is a file with a way of storing an object that `_LOADERS` does not list, or with another skops
protocol than the one the reviewed skops writes (`_PROTOCOL`): the names checked would not be the
ones built.

It also holds only for the versions read. `_REVIEWED` lists them as major.minor for each library;
with another version installed the types count as not trusted, a project has to list them, and the
message says which versions Lakana knows. utilsforecast, which statsforecast runs, was read too but
is not checked: it is not a type of a stored model.

`StatsForecast` calls the models it holds. It is trusted only in a file whose other objects are
reviewed types, types the project lists, and objects of Python and numpy. Beside an object of
another library that only skops trusts, such as a scikit-learn estimator, the project has to list
it as well.

**To add a type, or to raise a library's version** in the dependency group `forecasting`: read the
class and everything its methods reach in the version the group pins, compiled code included, then
write or renew its row and `_REVIEWED` in the same change.
`packages/lakana/tests/test_model_types.py` compares this page with the list; it cannot check the
reading. `packages/lakana/tests/test_forecasting_formats_integration.py` stores real models of both
libraries and names, for each, the types that are left out (`uv run --group forecasting pytest -m
integration` with that file).

## Trusted

Versions read: statsforecast 2.1.1 with utilsforecast 0.2.17, pandas 2.3.3 and 3.1.2, skops 0.16.0.
statsforecast 2.1.1 itself asks for pandas below 3; a later release may not.

| Type | Verdict | Reason | Version read |
| --- | --- | --- | --- |
| `statsforecast.core.StatsForecast` | trusted | Plain attributes. Calls the models it holds, each of which needs trust itself (see above), and `df_constructor`, which can only be a trusted class. Paths come only from the caller. | statsforecast 2.1.1, utilsforecast 0.2.17 |
| `statsforecast.core.GroupedArray` | trusted | Plain attributes; slices numpy arrays, whose bounds numpy checks. | statsforecast 2.1.1 |
| `statsforecast.models.SeasonalNaive` | trusted | Plain attributes; repeats past values with numpy. | statsforecast 2.1.1 |
| `statsforecast.utils.results` | trusted | A named tuple without methods of its own. | statsforecast 2.1.1 |
| `pandas.core.frame.DataFrame` | trusted | Only as a class kept as a value (`df_constructor` of `StatsForecast`); its constructor builds a table from data. | pandas 2.3.3 |
| `pandas.DataFrame` | trusted | The same class under the name pandas 3 gives it, only as a value. | pandas 3.1.2 |
| `pandas._libs.tslibs.offsets.Day` | trusted | Constructor takes one number. | pandas 2.3.3, 3.1.2 |
| `pandas._libs.tslibs.offsets.Hour` | trusted | Constructor takes one number. | pandas 2.3.3, 3.1.2 |
| `pandas._libs.tslibs.offsets.Minute` | trusted | Constructor takes one number. | pandas 2.3.3, 3.1.2 |
| `pandas._libs.tslibs.offsets.Second` | trusted | Constructor takes one number. | pandas 2.3.3, 3.1.2 |
| `pandas._libs.tslibs.offsets.Week` | trusted | Constructor takes numbers and a flag. | pandas 2.3.3, 3.1.2 |
| `pandas._libs.tslibs.offsets.MonthBegin` | trusted | Constructor takes a number and a flag. | pandas 2.3.3, 3.1.2 |
| `pandas._libs.tslibs.offsets.MonthEnd` | trusted | Constructor takes a number and a flag. | pandas 2.3.3, 3.1.2 |
| `pandas._libs.tslibs.offsets.QuarterBegin` | trusted | Constructor takes numbers and a flag. | pandas 2.3.3, 3.1.2 |
| `pandas._libs.tslibs.offsets.QuarterEnd` | trusted | Constructor takes numbers and a flag. | pandas 2.3.3, 3.1.2 |
| `pandas._libs.tslibs.offsets.YearBegin` | trusted | Constructor takes numbers and a flag. | pandas 2.3.3, 3.1.2 |
| `pandas._libs.tslibs.offsets.YearEnd` | trusted | Constructor takes numbers and a flag. | pandas 2.3.3, 3.1.2 |

## Left out

A project that lists one of these trusts everyone who can store a version of the model.

| Type | Verdict | Reason | Version read |
| --- | --- | --- | --- |
| `statsforecast.models.AutoTheta` | left out | Not trusted, because it does not check its state. | statsforecast 2.1.1 |
| `statsforecast.models.AutoCES` | left out | Not trusted, because it does not check its state. | statsforecast 2.1.1 |
| `statsforecast.models.AutoETS` | left out | Not trusted, because it does not check its state. | statsforecast 2.1.1 |
| `statsforecast.models.AutoARIMA` | left out | Not trusted, because it does not check its state. | statsforecast 2.1.1 |
| `statsforecast.models.MSTL` | left out | Not trusted, because it does not check its state. | statsforecast 2.1.1 |
| `sktime.forecasting.naive._naive.NaiveForecaster` | left out | Not trusted, because it does not check its state. | sktime 1.3.0 |
| `sktime.forecasting.trend._polynomial_trend_forecaster.PolynomialTrendForecaster` | left out | Not trusted, because it does not check its state. | sktime 1.3.0 |
| `sktime.forecasting.compose._reduce.RecursiveTabularRegressionForecaster` | left out | Not trusted, because it does not check its state. | sktime 1.3.0 |
| `sktime.transformations.detrend._deseasonalize.Deseasonalizer` | left out | Not trusted, because it does not check its state. | sktime 1.3.0 |
| `sktime.forecasting.compose._pipeline.TransformedTargetForecaster` | left out | Not trusted, because it does not check its state. | sktime 1.3.0 |
| `statsmodels.base.data.PandasData` | left out | Not trusted, because it does not check its state. | statsmodels 0.15.0 |
| `sktime.forecasting.base._fh.ForecastingHorizon` | left out | Read, and not needed: no trusted type holds it. | sktime 1.3.0 |
| `sktime.forecasting.exp_smoothing.ExponentialSmoothing` | left out | Not reviewed: it holds a type that is left out. | none |
| `sktime.forecasting.theta.ThetaForecaster` | left out | Not reviewed: it holds a type that is left out. | none |
| `statsmodels.tsa.holtwinters.model.ExponentialSmoothing` | left out | Not reviewed: it holds a type that is left out. | none |
| `statsmodels.tsa.holtwinters.results.HoltWintersResults` | left out | Not reviewed: it holds a type that is left out. | none |
| `statsmodels.tsa.holtwinters.results.HoltWintersResultsWrapper` | left out | Not reviewed: it holds a type that is left out. | none |
| `pandas._libs.tslibs.period.Period` | left out | Not reviewed: seen only beside a type that is left out. | none |
| `numpy.dtype` | left out | Not reviewed: seen only beside a type that is left out. | none |
| `scipy.optimize._optimize.OptimizeResult` | left out | Not reviewed: seen only beside a type that is left out. | none |
| `scipy.optimize._lbfgsb_py.LbfgsInvHessProduct` | left out | Not reviewed: seen only beside a type that is left out. | none |
