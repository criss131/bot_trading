import copy
import os
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ["BOT_SIN_ACTUALIZACIONES"] = "1"   # las pruebas no consultan GitHub

from bot.config import load_config  # noqa: E402


def synthetic_ohlcv(n: int = 3000, seed: int = 0, end: pd.Timestamp | None = None,
                    freq: str = "h") -> pd.DataFrame:
    """Paseo aleatorio con algo de autocorrelación para que el modelo tenga algo que aprender."""
    rng = np.random.default_rng(seed)
    end = end or (pd.Timestamp.now(tz="UTC").floor(freq) - pd.Timedelta(freq if freq[0].isdigit() else "1" + freq))
    idx = pd.date_range(end=end, periods=n, freq=freq, tz="UTC")
    eps = rng.normal(0, 0.006, n)
    r = np.zeros(n)
    for t in range(1, n):
        r[t] = 0.15 * r[t - 1] + eps[t]
    close = 30000 * np.exp(np.cumsum(r))
    open_ = np.r_[close[0], close[:-1]]
    spread = np.abs(rng.normal(0, 0.004, n)) * close
    high = np.maximum(open_, close) + spread
    low = np.minimum(open_, close) - spread
    vol = rng.lognormal(3, 0.5, n)
    return pd.DataFrame({"open": open_, "high": high, "low": low, "close": close, "volume": vol},
                        index=idx.rename("timestamp"))


@pytest.fixture
def df():
    return synthetic_ohlcv()


@pytest.fixture
def cfg(tmp_path):
    c = copy.deepcopy(load_config())
    c["paths"] = {
        "data_dir": str(tmp_path),
        "model_path": str(tmp_path / "model.joblib"),
        "state_path": str(tmp_path / "state.json"),
        "log_path": str(tmp_path / "bot.log"),
    }
    c["model"]["n_splits"] = 3
    c["strategy"]["exit_threshold"] = 0.30   # los tests cubren también la salida por señal
    c["live"]["max_signal_delay"] = 1.0  # los datos sintéticos terminan en la última hora en punto
    c["model"]["lightgbm"]["n_estimators"] = 50
    return c


class FakeExchange:
    """Imita la parte de ccxt que usa el PaperBroker."""
    rateLimit = 0

    def __init__(self, df: pd.DataFrame):
        self.df = df
        self.price = float(df["close"].iloc[-1])

    def parse_timeframe(self, tf):
        import ccxt
        return ccxt.Exchange.parse_timeframe(tf)

    def fetch_ohlcv(self, symbol, tf, since=None, limit=500):
        d = self.df
        if since is not None:
            d = d[d.index >= pd.to_datetime(since, unit="ms", utc=True)].iloc[:limit]
        else:
            d = d.iloc[-limit:]
        return [[int(ts.timestamp() * 1000), *row] for ts, row in zip(d.index, d.to_numpy())]

    def fetch_ticker(self, symbol):
        return {"last": self.price}
