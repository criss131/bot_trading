"""GARCH: estima bien, no mira el futuro y se integra al modelo, al backtest y al panel."""
import copy

import numpy as np
import pandas as pd

from bot import garch, panel_utils as pu
from bot.features import build_features, stop_vol
from bot.model import make_dataset, predict_last, train_final


def _simulate(n=3000, omega=0.05, alpha=0.1, beta=0.85, seed=0):
    rng = np.random.default_rng(seed)
    r, s2 = np.zeros(n), omega / (1 - alpha - beta)
    for t in range(n):
        r[t] = np.sqrt(s2) * rng.standard_normal()
        s2 = omega + alpha * r[t] ** 2 + beta * s2
    return r


def test_recupera_parametros():
    mu, om, a, b = garch.fit(_simulate())
    assert abs(a - 0.1) < 0.05 and abs(b - 0.85) < 0.07 and abs(a + b - 0.95) < 0.04


def test_pronostico_no_mira_el_futuro(df):
    full = garch.forecast(df["close"])
    part = garch.forecast(df["close"].iloc[:1777])
    assert np.allclose(full.iloc[:1777], part, equal_nan=True)
    assert full.iloc[401:].notna().all() and full.iloc[:401].isna().all()


def test_features_y_stops(df, cfg):
    X = build_features(df, {"window": 400, "step": 100})
    assert {"garch_vol", "garch_ratio"} <= set(X.columns)
    c = copy.deepcopy(cfg)
    c["volatility"] = {"garch_stops": True}
    a0, a1 = stop_vol(df, cfg), stop_vol(df, c)
    assert (a0 == stop_vol(df)).all()
    ratio = (a1 / a0).iloc[500:]
    assert ratio.between(0.5, 2.0).all() and ratio.std() > 0


def test_modelo_con_garch(df, cfg, tmp_path):
    c = copy.deepcopy(cfg)
    c["volatility"] = {"garch_features": True}
    c["paths"]["model_path"] = str(tmp_path / "m.joblib")
    X, _ = make_dataset(df, c)
    assert "garch_vol" in X.columns
    bundle = train_final(df, c)
    assert bundle["garch"] and "garch_ratio" in bundle["features"]
    p = predict_last(bundle, df.iloc[-500:])        # en vivo el bot baja 500 velas
    assert 0 <= p["long"] <= 1


def test_panel_tolera_config_vieja():
    cfg = {"strategy": {"enter_threshold": 0.5}}
    assert pu.get_in(cfg, ("volatility", "garch_features"), False) is False
    pu.set_in(cfg, ("volatility", "garch_features"), True)
    assert cfg["volatility"]["garch_features"] is True
