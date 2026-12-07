import numpy as np
from sklearn.base import BaseEstimator, RegressorMixin, clone

LAT_MAX = 10001


class CambioLog(BaseEstimator, RegressorMixin):
    """Learns log1p(future) - log_lat_actual and adds it back to the current latency."""
    def __init__(self, regressor, base_col="log_lat_actual"):
        self.regressor = regressor
        self.base_col = base_col

    def fit(self, X, y):
        base = X[self.base_col].values
        self.regressor_ = clone(self.regressor).fit(X, np.log1p(y) - base)
        return self

    def predict(self, X):
        base = X[self.base_col].values
        return np.clip(np.expm1(base + self.regressor_.predict(X)), 1, LAT_MAX)