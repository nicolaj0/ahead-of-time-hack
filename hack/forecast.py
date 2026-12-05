"""Timestral forecast (quantiles) and backtest on a period the model has never seen."""
import functools
import os

import numpy as np
import pandas as pd


@functools.lru_cache(maxsize=2)
def model(name=None):
    from timestral import TimestralForecaster

    return TimestralForecaster.from_pretrained(name or os.getenv("TIMESTRAL_MODEL", "mistralai/Timestral-28M"))


def forecast(s, horizon, name=None):
    """Forecast of the `horizon` steps after series `s`: dated DataFrame with q10, median, q90."""
    fc = model(name).forecast(s.to_numpy(dtype="float32"), prediction_length=horizon)
    freq = s.index.freq or pd.infer_freq(s.index)
    idx = pd.date_range(s.index[-1], periods=horizon + 1, freq=freq)[1:]
    col = lambda a: np.asarray(a).reshape(-1)[:horizon]
    return pd.DataFrame({"q10": col(fc.quantile(0.1)), "median": col(fc.median), "q90": col(fc.quantile(0.9))},
                        index=idx)


def backtest(s, horizon, season=7, name=None):
    """Hide the last `horizon` points, forecast from the rest, compare with reality and with a naive model
    (last season repeated). `gain` > 0: Timestral beats the naive model; `coverage_80` should be about 0.8."""
    train, actual = s.iloc[:-horizon], s.iloc[-horizon:]
    fc = forecast(train, horizon, name)
    naive = np.resize(train.iloc[-season:].to_numpy(dtype=float), horizon)
    a = actual.to_numpy(dtype=float)
    ok = ~np.isnan(a)
    mae = float(np.abs(fc["median"].to_numpy()[ok] - a[ok]).mean())
    mae_naive = float(np.abs(naive[ok] - a[ok]).mean())
    cover = float(((a[ok] >= fc["q10"].to_numpy()[ok]) & (a[ok] <= fc["q90"].to_numpy()[ok])).mean())
    mape = float((np.abs(fc["median"].to_numpy()[ok] - a[ok]) / np.maximum(np.abs(a[ok]), 1e-9)).mean())
    return {"forecast": fc, "actual": actual, "naive": pd.Series(naive, index=actual.index),
            "mae": mae, "mae_naive": mae_naive, "gain": 1 - mae / mae_naive if mae_naive else 0.0,
            "mape": mape, "coverage_80": cover}
