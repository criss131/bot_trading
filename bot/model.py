"""Entrenamiento con validación walk-forward y persistencia del modelo.

En spot se entrena un modelo (largos). En futuros con cortos habilitados se entrenan dos:
uno que estima P(un largo gane) y otro P(un corto gane).
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone

import joblib
import numpy as np
import pandas as pd
from sklearn.ensemble import RandomForestClassifier
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import precision_score, roc_auc_score
from sklearn.model_selection import TimeSeriesSplit
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler

from .config import decision_minutes, decision_seconds, hourly, leverage, roll_n
from .features import atr, bar_slot, build_features, rolling_bars, stop_vol, triple_barrier_labels, volatility_cfg

log = logging.getLogger("bot")
SIDES = {"long": 1, "short": -1}


def sides_for(cfg: dict) -> list[str]:
    if cfg.get("market") == "futures" and cfg["futures"].get("allow_short", False):
        return ["long", "short"]
    return ["long"]


def make_model(cfg: dict):
    kind = cfg["model"]["type"]
    params = dict(cfg["model"].get(kind, {}))
    if kind == "lightgbm":
        from lightgbm import LGBMClassifier
        return LGBMClassifier(**params)
    if kind == "random_forest":
        return RandomForestClassifier(**params)
    if kind == "logistic":
        return make_pipeline(StandardScaler(), LogisticRegression(**params))
    raise ValueError(f"Tipo de modelo desconocido: {kind}")


def garch_params(cfg: dict) -> dict | None:
    v = volatility_cfg(cfg)
    return {"window": v["window"], "step": v["step"]} if v["garch_features"] else None


def _dataset_one(bars: pd.DataFrame, cfg: dict, side: str) -> tuple[pd.DataFrame, pd.Series]:
    lab = cfg["label"]
    X = build_features(bars, garch_params(cfg))
    y = triple_barrier_labels(bars, lab["horizon"], lab["take_mult"], lab["stop_mult"], SIDES[side],
                              atr_series=stop_vol(bars, cfg))
    data = X.join(y).dropna()
    return data.drop(columns="y"), data["y"].astype(int)


def make_dataset(df: pd.DataFrame, cfg: dict, side: str = "long") -> tuple[pd.DataFrame, pd.Series]:
    """Features y etiquetas. En modo horario `df` son velas de 1h: se arman las 4 series de velas de
    4h desfasadas (cada una con sus propios indicadores y etiquetas) y se juntan por fecha."""
    if not hourly(cfg):
        return _dataset_one(df, cfg, side)
    n = roll_n(cfg)
    parts = [_dataset_one(rolling_bars(df, n, o), cfg, side) for o in range(n)]
    X = pd.concat([p[0] for p in parts]).sort_index()
    y = pd.concat([p[1] for p in parts]).reindex(X.index)
    return X, y


def stop_atr(df: pd.DataFrame, cfg: dict) -> pd.Series:
    """ATR con el que se ponen stop y take. En modo horario es el ATR de la vela de 4h que cierra en cada hora."""
    if not hourly(cfg):
        return stop_vol(df, cfg)
    n = roll_n(cfg)
    return pd.concat([stop_vol(rolling_bars(df, n, o), cfg) for o in range(n)]).sort_index()


def walk_forward(df: pd.DataFrame, cfg: dict, side: str = "long") -> tuple[pd.Series, list[dict]]:
    """Entrena en el pasado y predice el futuro, bloque por bloque.

    `gap=horizon` purga las velas cuya etiqueta se solapa con el bloque de prueba,
    evitando que información del futuro se filtre al entrenamiento.
    Devuelve las probabilidades fuera de muestra (OOS) y métricas por bloque.
    """
    X, y = make_dataset(df, cfg, side)
    horizon = cfg["label"]["horizon"]
    thr = cfg["strategy"]["enter_threshold"]
    # purga: en modo horario hay 4 filas por cada vela de 4h, así que el hueco es 4 veces mayor
    gap = horizon * roll_n(cfg)
    tss = TimeSeriesSplit(n_splits=cfg["model"]["n_splits"], gap=gap)
    oos = pd.Series(np.nan, index=X.index, name=f"proba_{side}")
    folds = []
    for i, (tr, te) in enumerate(tss.split(X), 1):
        m = make_model(cfg)
        m.fit(X.iloc[tr], y.iloc[tr])
        p = m.predict_proba(X.iloc[te])[:, 1]
        oos.iloc[te] = p
        yt = y.iloc[te]
        fold = {
            "fold": i,
            "desde": X.index[te[0]].date().isoformat(),
            "hasta": X.index[te[-1]].date().isoformat(),
            "auc": roc_auc_score(yt, p) if yt.nunique() > 1 else float("nan"),
            "tasa_base": float(yt.mean()),
            "precision@thr": precision_score(yt, p > thr, zero_division=0),
            "senales": int((p > thr).sum()),
        }
        folds.append(fold)
        log.info("[%s] Fold %d %s→%s | AUC %.3f | base %.2f | precisión@%.2f %.2f | señales %d",
                 side, i, fold["desde"], fold["hasta"], fold["auc"], fold["tasa_base"],
                 thr, fold["precision@thr"], fold["senales"])
    return oos, folds


def train_final(df: pd.DataFrame, cfg: dict) -> dict:
    """Entrena con todos los datos (un modelo por lado) y guarda el bundle para operar."""
    models, features, n = {}, None, 0
    for side in sides_for(cfg):
        X, y = make_dataset(df, cfg, side)
        m = make_model(cfg)
        m.fit(X, y)
        models[side] = m
        features, n, last = list(X.columns), len(X), X.index[-1]
    bundle = {
        "model": models["long"],         # compatibilidad con versiones anteriores
        "models": models,
        "features": features,
        "model_type": cfg["model"]["type"],
        "symbol": cfg["symbol"],
        "market": cfg.get("market", "spot"),
        "leverage": leverage(cfg),            # el filtro se evaluó con este apalancamiento
        "timeframe": cfg["timeframe"],
        "hourly": hourly(cfg),
        "decision_minutes": decision_minutes(cfg),       # velas base (min) de las series desfasadas
        "decision_seconds": decision_seconds(cfg),       # cada cuánto decide en vivo
        "roll_n": roll_n(cfg),
        "garch": garch_params(cfg),
        "volatility": volatility_cfg(cfg),
        "trained_until": last.isoformat(),
        "trained_at": datetime.now(timezone.utc).isoformat(),
        "n_samples": n,
    }
    joblib.dump(bundle, cfg["paths"]["model_path"])
    log.info("Modelo %s (%s) guardado en %s (%d muestras, hasta %s)", bundle["model_type"],
             "+".join(models), cfg["paths"]["model_path"], n, bundle["trained_until"])
    imp = feature_importance(bundle)
    if imp is not None:
        log.info("Features más importantes:\n%s", imp.head(10).to_string())
    return bundle


def feature_importance(bundle: dict, side: str = "long") -> pd.Series | None:
    m = bundle.get("models", {}).get(side, bundle["model"])
    if hasattr(m, "feature_importances_"):
        vals = m.feature_importances_
    elif hasattr(m, "steps"):
        vals = np.abs(m.steps[-1][1].coef_[0])
    else:
        return None
    return pd.Series(vals, index=bundle["features"]).sort_values(ascending=False)


def load_bundle(path: str) -> dict:
    return joblib.load(path)


def predict_last(bundle: dict, df: pd.DataFrame, bars_ready: bool = False) -> dict:
    """Probabilidades para la última vela cerrada: {"long": p, "short": p o None}.

    En modo horario `df` son velas de 1h: se arma la serie de 4h que termina en la última hora cerrada.
    """
    if bundle.get("hourly") and not bars_ready:   # bars_ready: ya vienen las velas armadas (vela "hasta ahora")
        n, dm = bundle.get("roll_n", 4), bundle.get("decision_minutes") or 60
        df = rolling_bars(df, n, int(bar_slot(df.index[-1:], n, dm)[0]), base_minutes=dm)
    X = build_features(df, bundle.get("garch"))[bundle["features"]]
    row = X.iloc[[-1]]
    if row.isna().any(axis=None):
        raise ValueError("Faltan velas para calcular los indicadores (se necesitan > 200).")
    models = bundle.get("models", {"long": bundle["model"]})
    return {side: (float(models[side].predict_proba(row)[:, 1][0]) if side in models else None)
            for side in ("long", "short")}
