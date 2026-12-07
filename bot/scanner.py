"""Escáner: ¿qué monedas son factibles de operar hoy?

Rápido   → toma las monedas con más volumen y revisa condiciones de mercado objetivas:
           liquidez, spread, volatilidad útil, antigüedad, funding (futuros) y orden mínima.
Completo → a las que pasan, les corre el modelo (walk-forward + backtest fuera de muestra +
           filtro de calidad, que exige rentabilidad en todo el periodo Y en los últimos 90 días).
           Se ordenan por rentabilidad reciente. Solo las aprobadas muestran ventaja hoy.

Nada de esto predice precios: dice dónde las condiciones y el modelo son razonables.
"""
from __future__ import annotations

import copy
import logging
from pathlib import Path

import numpy as np
import pandas as pd

from .config import ccxt_symbol, leverage
from .data import ohlcv_to_df, public_exchange
from .features import atr

log = logging.getLogger("bot")

STABLES = {"USDT", "USDC", "FDUSD", "TUSD", "BUSD", "DAI", "USDP", "USDE", "USD1", "PYUSD", "EUR", "EURI",
           "AEUR", "XUSD", "USDS", "BFUSD", "RLUSD", "GUSD", "UST", "USTC", "PAXG", "XAUT"}
LEVERAGED_TOKENS = ("UP", "DOWN", "BULL", "BEAR")


def _ok_base(base: str) -> bool:
    if base in STABLES:
        return False
    return not any(base.endswith(s) and len(base) > len(s) + 1 for s in LEVERAGED_TOKENS)


def candidates(ex, market: str, quote: str = "USDT", top: int = 25) -> pd.DataFrame:
    """Las `top` monedas con más volumen en 24h para el mercado elegido."""
    ex.load_markets()
    params = {"type": "spot"} if market == "spot" else {"subType": "linear"}
    tickers = ex.fetch_tickers(params=params)
    rows = []
    for sym, t in tickers.items():
        m = ex.markets.get(sym)
        if not m or m.get("active") is False or not _ok_base(m["base"]):
            continue
        if market == "spot" and not (m.get("spot") and m.get("quote") == quote):
            continue
        if market == "futures" and not (m.get("swap") and m.get("linear") and m.get("settle") == quote):
            continue
        rows.append({"moneda": f"{m['base']}/{quote}", "simbolo": sym,
                     "volumen_24h": float(t.get("quoteVolume") or 0), "precio": t.get("last"),
                     "cambio_24h_%": t.get("percentage"), "bid": t.get("bid"), "ask": t.get("ask"),
                     "min_orden": max(float(((m.get("limits") or {}).get("cost") or {}).get("min") or 0),
                                      float(((m.get("limits") or {}).get("amount") or {}).get("min") or 0)
                                      * float(t.get("last") or 0) * float(m.get("contractSize") or 1))})
    df = pd.DataFrame(rows)
    if df.empty:
        return df
    df = df.sort_values("volumen_24h", ascending=False).head(top).reset_index(drop=True)
    # Spread: los tickers de futuros de Binance no traen bid/ask, se piden aparte
    if df["bid"].isna().any() and hasattr(ex, "fetch_bids_asks"):
        try:
            ba = ex.fetch_bids_asks(list(df["simbolo"]))
            df["bid"] = [ba.get(s, {}).get("bid", b) for s, b in zip(df["simbolo"], df["bid"])]
            df["ask"] = [ba.get(s, {}).get("ask", a) for s, a in zip(df["simbolo"], df["ask"])]
        except Exception as e:  # el spread es informativo: no se bloquea si falla
            log.warning("No se pudo obtener el spread: %s", e)
    mid = (df["bid"].astype(float) + df["ask"].astype(float)) / 2
    df["spread_%"] = (df["ask"].astype(float) - df["bid"].astype(float)) / mid * 100
    return df.drop(columns=["bid", "ask"])


def market_metrics(ex, sym: str, timeframe: str) -> dict:
    """Volatilidad reciente (ATR % por vela), tendencia de 30 días y antigüedad."""
    rows = ex.fetch_ohlcv(sym, timeframe, limit=720)
    d = ohlcv_to_df(rows)
    out = {"atr_%": np.nan, "ret_30d_%": np.nan, "historia_dias": np.nan}
    if len(d) > 50:
        out["atr_%"] = float((atr(d) / d["close"]).iloc[-200:].median() * 100)
        out["ret_30d_%"] = float((d["close"].iloc[-1] / d["close"].iloc[0] - 1) * 100)
    first = ex.fetch_ohlcv(sym, "1d", since=ex.parse8601("2015-01-01T00:00:00Z"), limit=1)
    if first:
        out["historia_dias"] = (pd.Timestamp.now(tz="UTC") - pd.Timestamp(first[0][0], unit="ms", tz="UTC")).days
    return out


def funding_rates(ex, symbols: list[str]) -> dict:
    try:
        fr = ex.fetch_funding_rates(symbols)
        return {s: float(v.get("fundingRate") or 0) for s, v in fr.items()}
    except Exception as e:
        log.warning("No se pudo leer el funding: %s", e)
        return {}


def quick_scan(cfg: dict, market: str, exchange=None) -> pd.DataFrame:
    sc = cfg["scanner"]
    ex = exchange or public_exchange(cfg["exchange"], market)
    df = candidates(ex, market, top=sc["top_by_volume"])
    if df.empty:
        return df
    log.info("Revisando %d monedas con más volumen en %s...", len(df), market)
    metrics = []
    for sym in df["simbolo"]:
        try:
            metrics.append(market_metrics(ex, sym, cfg["timeframe"]))
        except Exception as e:
            log.warning("%s: %s", sym, e)
            metrics.append({"atr_%": np.nan, "ret_30d_%": np.nan, "historia_dias": np.nan})
    df = pd.concat([df, pd.DataFrame(metrics)], axis=1)
    if market == "futures":
        fr = funding_rates(ex, list(df["simbolo"]))
        df["funding_8h_%"] = [fr.get(s, np.nan) * 100 for s in df["simbolo"]]

    # ---- criterios
    lev = leverage({**cfg, "market": market})
    budget = cfg["live"]["max_capital_quote"] * cfg["risk"]["max_position_pct"] * lev
    lo, hi = sc["atr_pct_range"]
    checks = {
        "liquidez": df["volumen_24h"] >= sc["min_quote_volume_24h"],
        "spread": df["spread_%"].isna() | (df["spread_%"] <= sc["max_spread_pct"]),
        "volatilidad": df["atr_%"].between(lo, hi),
        "antigüedad": df["historia_dias"] >= sc["min_history_days"],
        "orden_mínima": df["min_orden"] <= budget,
    }
    if market == "futures":
        checks["funding"] = df["funding_8h_%"].isna() | (df["funding_8h_%"].abs() <= sc["max_abs_funding_8h"] * 100)
    reasons = {
        "liquidez": "poco volumen", "spread": "spread alto", "volatilidad": "volatilidad fuera de rango",
        "antigüedad": "muy nueva", "orden_mínima": f"orden mínima > presupuesto ({budget:.0f} USDT)",
        "funding": "funding extremo",
    }
    for k, v in checks.items():
        df[f"ok_{k}"] = v.fillna(False)
    df["factible"] = np.logical_and.reduce([df[f"ok_{k}"] for k in checks])
    df["motivo"] = [", ".join(reasons[k] for k in checks if not row[f"ok_{k}"]) or "—"
                    for _, row in df.iterrows()]
    df["mercado"] = market
    df["escaneado"] = pd.Timestamp.now(tz="UTC").isoformat(timespec="minutes")
    return df


def _sorted(df: pd.DataFrame) -> pd.DataFrame:
    order = {"aprobado": 0, "no aprobado": 1, "error": 2, None: 3}
    d = df.copy()
    d["_o"] = d["filtro"].map(order).fillna(3)
    d["_s"] = pd.to_numeric(d["ret_reciente_%"], errors="coerce").fillna(-99)  # más rentable ahora, primero
    return d.sort_values(["_o", "_s"], ascending=[True, False]).drop(columns=["_o", "_s"]).reset_index(drop=True)


def full_scan(cfg: dict, quick: pd.DataFrame, market: str, on_progress=None) -> pd.DataFrame:
    """Corre el modelo en las monedas factibles (las de más volumen primero).

    on_progress(df_parcial, hechas, total, moneda_siguiente): se llama antes de cada moneda y al final, para que el
    panel muestre el avance y para guardar lo ya evaluado (si el escaneo se corta, no se pierde)."""
    from .auto import evaluate
    from .data import download

    df = quick.copy()
    for col in ("auc", "sharpe", "retorno_%", "ret_reciente_%", "max_dd_%", "operaciones", "lados", "filtro",
                "motivo_modelo"):
        df[col] = None
    todo = df.index[df["factible"]][: cfg["scanner"]["max_full_evaluations"]]
    for k, i in enumerate(todo):
        coin = df.at[i, "moneda"]
        if on_progress:
            on_progress(_sorted(df), k, len(todo), coin)
        c = copy.deepcopy(cfg)
        c["symbol"], c["market"] = coin, market
        c["ccxt_symbol"] = ccxt_symbol(coin, market)   # los datos se guardan con el nombre de esta moneda
        c["dry_run"]["starting_quote"] = float(cfg["live"]["max_capital_quote"])   # el capital con el que operaría
        log.info("Evaluando el modelo en %s (%s)...", coin, market)
        try:
            data = download(c)
            gate = evaluate(data, c)
        except (Exception, SystemExit) as e:
            log.warning("%s: no se pudo evaluar: %s", coin, e)
            df.at[i, "filtro"] = "error"
            df.at[i, "motivo_modelo"] = f"no se pudo evaluar: {str(e)[:120]}"
            continue
        m = gate["metrics"]
        df.at[i, "auc"] = round(gate["auc"], 3)
        df.at[i, "sharpe"] = round(m["bot"]["sharpe"], 2)
        df.at[i, "retorno_%"] = round(m["bot"]["retorno_total"] * 100, 1)
        df.at[i, "ret_reciente_%"] = round(gate.get("recent_return", 0.0) * 100, 1)
        df.at[i, "max_dd_%"] = round(m["bot"]["max_drawdown"] * 100, 1)
        df.at[i, "operaciones"] = m["operaciones"]
        df.at[i, "lados"] = "+".join(gate["sides"])
        df.at[i, "filtro"] = "aprobado" if gate["passed"] else "no aprobado"
        df.at[i, "motivo_modelo"] = "; ".join(gate.get("reasons") or []) or "—"
    if on_progress:
        on_progress(_sorted(df), len(todo), len(todo), None)
    return _sorted(df)


def scan_file(cfg: dict, market: str) -> Path:
    return Path(cfg["paths"]["data_dir"]) / f"scan_{market}.csv"


def format_scan(df: pd.DataFrame) -> str:
    cols = ["moneda", "factible", "motivo", "volumen_24h", "atr_%", "spread_%", "historia_dias"]
    if "funding_8h_%" in df:
        cols.append("funding_8h_%")
    if "filtro" in df:
        cols += ["filtro", "motivo_modelo", "ret_reciente_%", "retorno_%", "sharpe", "auc", "max_dd_%", "lados"]
    out = df[cols].copy()
    out["volumen_24h"] = (out["volumen_24h"] / 1e6).round(1).astype(str) + "M"
    for c in ("atr_%", "spread_%", "funding_8h_%"):
        if c in out:
            out[c] = pd.to_numeric(out[c], errors="coerce").round(3)
    return out.to_string(index=False)
