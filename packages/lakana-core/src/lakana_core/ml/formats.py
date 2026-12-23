"""The formats a model version may be stored in, and the limits of its record.

A leaf module: the SDK keeps its own copy of these values (it depends on no server package),
and a parity test pins both.
"""

from typing import Final

MODEL_FORMATS: Final[tuple[str, ...]] = ("skops", "skops-arrow", "lightgbm", "xgboost", "pickle")
"""Every format a model version may be stored in."""

RUNS_CODE_FORMATS: Final[frozenset[str]] = frozenset({"pickle"})
"""The formats whose loading runs code that the file carries; a version in one is marked."""

XGBOOST_CLASSES: Final[tuple[str, ...]] = (
    "xgboost.Booster",
    "xgboost.XGBClassifier",
    "xgboost.XGBRegressor",
    "xgboost.XGBRanker",
)
"""The only classes an XGBoost version is restored as; never a class named by the record."""

MAX_PARAMS: Final = 256
"""Most params one version records."""
MAX_METRICS: Final = 256
"""Most metrics one version records."""
MAX_FEATURES: Final = 2_000
"""Most features one version records."""
MAX_PARAM_TEXT: Final = 1_000
"""Most characters of a param that is a text."""
MAX_TRAINING_SETS: Final = 16
"""Most training sets one version records."""
MAX_TRAINING_TABLES: Final = 64
"""Most feature tables one training set records."""
MAX_KEY_COLUMNS: Final = 32
"""Most key columns one feature table of a training set records."""
MAX_READS: Final = 1_000
"""Most query runs one version names as the reads it was trained on."""
NAME_PATTERN: Final = r"\A[A-Za-z0-9_][A-Za-z0-9_.:/-]{0,127}\Z"
"""What a param's or a metric's name may be."""
