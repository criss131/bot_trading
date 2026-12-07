"""Indicadores (features) y etiquetas de triple barrera.

Regla de oro: cada feature en la vela t solo usa información hasta t (sin mirar el futuro).
tests/test_features.py lo verifica.
"""
from __future__ import annotations

import numpy as np
import pandas as pd


def rsi(close: pd.Series, n: int = 14) -> pd.Series:
    delta = close.diff()
    up = delta.clip(lower=0).ewm(alpha=1 / n, adjust=False).mean()
    down = (-delta.clip(upper=0)).ewm(alpha=1 / n, adjust=False).mean()
    rs = up / down.replace(0, np.nan)
    return 100 - 100 / (1 + rs)


def atr(df: pd.DataFrame, n: int = 14) -> pd.Series:
    prev = df["close"].shift()
    tr = pd.concat(
        [df["high"] - df["low"], (df["high"] - prev).abs(), (df["low"] - prev).abs()], axis=1
    ).max(axis=1)
    return tr.ewm(alpha=1 / n, adjust=False).mean()


WARMUP = 200  # velas necesarias antes de que todos los indicadores sean válidos


def volatility_cfg(cfg: dict) -> dict:
    """Sección `volatility` con valores por defecto (todo apagado si no existe)."""
    from .garch import DEFAULTS
    v = dict(garch_features=False, garch_stops=False, **DEFAULTS)
    v.update(cfg.get("volatility") or {})
    return v


def stop_vol(df: pd.DataFrame, cfg: dict | None = None) -> pd.Series:
    """Distancia base de stop y take: el ATR, o el ATR ajustado por el pronóstico GARCH."""
    a = atr(df)
    v = volatility_cfg(cfg or {})
    if not v["garch_stops"]:
        return a
    from .garch import forecast, stop_scale
    g = forecast(df["close"], v["window"], v["step"])
    return a * stop_scale(df["close"], g).fillna(1.0)


def build_features(df: pd.DataFrame, garch: dict | None = None) -> pd.DataFrame:
    """garch: {"window", "step"} para añadir el pronóstico de volatilidad GARCH (None = no)."""
    c, v = df["close"], df["volume"]
    f = pd.DataFrame(index=df.index)
    logret = np.log(c).diff()

    for k in (1, 3, 6, 12, 24, 48):
        f[f"ret_{k}"] = np.log(c / c.shift(k))
    for w in (12, 24, 72):
        f[f"vol_{w}"] = logret.rolling(w).std()
    f["vol_ratio"] = f["vol_12"] / f["vol_72"]

    f["rsi_14"] = rsi(c, 14)
    f["rsi_6"] = rsi(c, 6)

    ema12 = c.ewm(span=12, adjust=False).mean()
    ema26 = c.ewm(span=26, adjust=False).mean()
    macd = ema12 - ema26
    f["macd_hist"] = (macd - macd.ewm(span=9, adjust=False).mean()) / c

    for s in (20, 50, 200):
        f[f"dist_ema_{s}"] = c / c.ewm(span=s, adjust=False).mean() - 1

    ma20, sd20 = c.rolling(20).mean(), c.rolling(20).std()
    f["bb_pctb"] = (c - (ma20 - 2 * sd20)) / (4 * sd20)
    f["atr_pct"] = atr(df) / c

    f["vol_z"] = (v - v.rolling(48).mean()) / v.rolling(48).std()
    f["range_pct"] = (df["high"] - df["low"]) / c
    f["body_pct"] = (c - df["open"]) / c
    f["dist_high_48"] = c / df["high"].rolling(48).max() - 1
    f["dist_low_48"] = c / df["low"].rolling(48).min() - 1

    if garch:
        from .garch import forecast
        g = forecast(c, garch.get("window", 400), garch.get("step", 100))
        f["garch_vol"] = g
        f["garch_ratio"] = g / f["vol_72"]        # >1: GARCH espera más movimiento que el reciente

    hour = df.index.hour
    dow = df.index.dayofweek
    f["hour_sin"], f["hour_cos"] = np.sin(2 * np.pi * hour / 24), np.cos(2 * np.pi * hour / 24)
    f["dow_sin"], f["dow_cos"] = np.sin(2 * np.pi * dow / 7), np.cos(2 * np.pi * dow / 7)

    f = f.replace([np.inf, -np.inf], np.nan)
    f.iloc[:WARMUP] = np.nan
    return f


def triple_barrier_labels(
    df: pd.DataFrame, horizon: int, take_mult: float, stop_mult: float, side: int = 1,
    atr_series: pd.Series | None = None,
) -> pd.Series:
    """Etiqueta de triple barrera.

    side=+1 (largo): 1 si el precio SUBE hasta el take antes de BAJAR hasta el stop.
    side=-1 (corto): 1 si el precio BAJA hasta el take antes de SUBIR hasta el stop.
    0 si toca primero el stop o se acaba el tiempo; NaN si no hay suficiente futuro.
    """
    close = df["close"].to_numpy()
    high = df["high"].to_numpy()
    low = df["low"].to_numpy()
    a = (atr(df) if atr_series is None else atr_series.reindex(df.index)).to_numpy()
    n = len(df)
    y = np.full(n, np.nan)
    for t in range(n - horizon):
        if not np.isfinite(a[t]) or a[t] <= 0:
            continue
        take = close[t] + side * take_mult * a[t]
        stop = close[t] - side * stop_mult * a[t]
        label = 0.0
        for j in range(t + 1, t + horizon + 1):
            # si en la misma vela se tocan ambos, se asume stop (conservador)
            if (side == 1 and low[j] <= stop) or (side == -1 and high[j] >= stop):
                break
            if (side == 1 and high[j] >= take) or (side == -1 and low[j] <= take):
                label = 1.0
                break
        y[t] = label
    return pd.Series(y, index=df.index, name="y")


def bar_slot(index: pd.DatetimeIndex, n: int, base_minutes: int) -> np.ndarray:
    """Posición de cada vela base dentro de su bloque de n (para elegir la serie desfasada)."""
    return ((index.hour * 60 + index.minute) // base_minutes) % n


def base_minutes_of(d1: pd.DataFrame) -> int:
    return max(1, int(pd.Series(d1.index[:50]).diff().median() / pd.Timedelta(minutes=1)))


def rolling_bars(d1: pd.DataFrame, n: int = 4, offset: int | None = None,
                 base_minutes: int | None = None) -> pd.DataFrame:
    """Velas de n velas base (p. ej. 4h = 4 de 1h o 48 de 5m). El índice es la hora de la ÚLTIMA vela
    base incluida.

    offset=None devuelve una vela por cada vela base (todas superpuestas); offset=k solo las que terminan
    en la posición k de su bloque, que forman una serie de velas sin superposición.
    Con offset = n-1 se obtienen las velas oficiales de Binance (00-04, 04-08... UTC).
    """
    bm = base_minutes or base_minutes_of(d1)
    r = pd.DataFrame({
        "open": d1["open"].shift(n - 1),
        "high": d1["high"].rolling(n).max(),
        "low": d1["low"].rolling(n).min(),
        "close": d1["close"],
        "volume": d1["volume"].rolling(n).sum(),
    }, index=d1.index)
    if offset is not None:
        r = r[bar_slot(r.index, n, bm) == offset]
    return r.dropna()
