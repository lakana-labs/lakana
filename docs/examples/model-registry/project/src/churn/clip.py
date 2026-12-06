"""A transformer of the project's own: skops loads it only when lakana.yaml trusts it."""

import numpy as np
from sklearn.base import BaseEstimator, TransformerMixin


class Clip(TransformerMixin, BaseEstimator):
    """Cap every value at `upper`, so a few very old customers do not dominate."""

    def __init__(self, upper: float = 500.0) -> None:
        self.upper = upper

    def fit(self, x: np.ndarray, y: np.ndarray | None = None) -> "Clip":
        return self

    def transform(self, x: np.ndarray) -> np.ndarray:
        return np.minimum(x, self.upper)
