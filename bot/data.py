"""Descarga y carga de velas OHLCV (endpoint público, no necesita API key)."""
from __future__ import annotations

import logging
import time
from pathlib import Path

import ccxt
import pandas as pd

log = logging.getLogger("bot")

COLUMNS = ["timestamp", "open", "high", "low", "close", "volume"]


def public_exchange(name: str, market: str = "spot") -> ccxt.Exchange:
    opts = {}
    if market == "futures":
        opts = {"defaultType": "future" if name.startswith("binance") else "swap"}
    return getattr(ccxt, name)({"enableRateLimit": True, "options": opts})


def ohlcv_to_df(rows: list[list]) -> pd.DataFrame:
    df = pd.DataFrame(rows, columns=COLUMNS)
    df["timestamp"] = pd.to_datetime(df["timestamp"], unit="ms", utc=True)
    df = df.drop_duplicates("timestamp").set_index("timestamp").sort_index()
    return df.astype(float)


def data_file(cfg: dict) -> Path:
    from .config import symbol_tag
    return Path(cfg["paths"]["data_dir"]) / f"{symbol_tag(cfg)}.csv"


def download(cfg: dict, exchange: ccxt.Exchange | None = None) -> pd.DataFrame:
    """Descarga el histórico paginando. Si ya existe un CSV, solo baja lo que falta."""
    ex = exchange or public_exchange(cfg["exchange"], cfg.get("market", "spot"))
    from .config import base_timeframe
    symbol = cfg.get("ccxt_symbol", cfg["symbol"])
    tf = base_timeframe(cfg)   # decisión intradía: se guardan las velas base (1h, 30m, 5m...)
    tf_ms = ex.parse_timeframe(tf) * 1000
    path = data_file(cfg)

    old = load(cfg) if path.exists() else None
    if old is not None and len(old):
        since = int(old.index[-1].timestamp() * 1000) + tf_ms
    else:
        since = ex.milliseconds() - cfg["history_days"] * 86_400_000

    rows: list[list] = []
    while True:
        batch = ex.fetch_ohlcv(symbol, tf, since=since, limit=1000)
        if not batch:
            break
        rows.extend(batch)
        since = batch[-1][0] + tf_ms
        done = since > ex.milliseconds() or len(batch) < 2
        if done or len(rows) % 20_000 < len(batch):   # con velas de 5m son cientos de lotes: avisa cada 20.000
            log.info("Descargadas %d velas (hasta %s)", len(rows),
                     pd.to_datetime(batch[-1][0], unit="ms", utc=True))
        if done:
            break
        time.sleep(ex.rateLimit / 1000)

    new = ohlcv_to_df(rows) if rows else pd.DataFrame(columns=COLUMNS[1:])
    df = pd.concat([old, new]) if old is not None else new
    df = df[~df.index.duplicated(keep="last")].sort_index()
    df = drop_unclosed(df, tf_ms)
    df.to_csv(path)
    log.info("Guardado %s (%d velas)", path, len(df))
    return df


def drop_unclosed(df: pd.DataFrame, tf_ms: int) -> pd.DataFrame:
    """Quita la última vela si todavía no ha cerrado."""
    if df.empty:
        return df
    now = pd.Timestamp.now(tz="UTC")
    if df.index[-1] + pd.Timedelta(milliseconds=tf_ms) > now:
        return df.iloc[:-1]
    return df


def load(cfg: dict) -> pd.DataFrame:
    path = data_file(cfg)
    if not path.exists():
        raise FileNotFoundError(f"No hay datos en {path}. Ejecuta primero: python main.py download")
    df = pd.read_csv(path, index_col="timestamp", parse_dates=True)
    if df.index.tz is None:
        df.index = df.index.tz_localize("UTC")
    return df.astype(float)
