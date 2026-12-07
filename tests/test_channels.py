"""Estrategia de multicanales: sin mirar el futuro, niveles coherentes y backtest con stop/take propios."""
import copy

import numpy as np
import pandas as pd
import pytest

from bot.backtest import run_backtest
from bot.channels import ChannelParams, backtest_channels, channel_signals, gate

from conftest import synthetic_ohlcv


@pytest.fixture
def fcfg(cfg):
    c = copy.deepcopy(cfg)
    c["market"] = "futures"
    c["futures"]["leverage"] = 2
    return c


@pytest.fixture
def data():
    return synthetic_ohlcv(n=3000, seed=3)


def _all_signals(out):
    return {k: v.copy() for k, v in out["probs"].items()} | {k: v.copy() for k, v in out["levels"].items()}


def test_hay_senales_en_ambos_lados(data, fcfg):
    out = channel_signals(data, fcfg, ChannelParams(ctx_factor=4))
    assert out["n_context_breaks"] > 0 and out["n_channels"] > 0
    assert out["n_long_signals"] > 0 and out["n_short_signals"] > 0


@pytest.mark.parametrize("cut", [1501, 2222, 2800])
def test_no_mira_el_futuro(data, fcfg, cut):
    """Las señales hasta la vela `cut` deben ser idénticas tengamos o no las velas posteriores."""
    p = ChannelParams(ctx_factor=4)
    full = _all_signals(channel_signals(data, fcfg, p))
    part = _all_signals(channel_signals(data.iloc[:cut], fcfg, p))
    for k in full:
        a, b = full[k].iloc[:cut].to_numpy(), part[k].to_numpy()
        assert np.allclose(a, b, equal_nan=True), k


def test_niveles_coherentes(data, fcfg):
    out = channel_signals(data, fcfg, ChannelParams(ctx_factor=4))
    c = data["close"]
    L = out["probs"]["long"] > 0
    S = out["probs"]["short"] > 0
    lv = out["levels"]
    assert (lv["long_stop"][L] < c[L]).all() and (lv["long_take"][L] > c[L]).all()
    assert (lv["short_stop"][S] > c[S]).all() and (lv["short_take"][S] < c[S]).all()


def test_spot_sin_cortos(data, cfg):
    c = copy.deepcopy(cfg)
    c["market"] = "spot"
    out = channel_signals(data, c, ChannelParams(ctx_factor=4))
    assert "short" not in out["probs"] and out["n_short_signals"] == 0


def test_backtest_usa_stop_y_take_del_canal(fcfg):
    """Una señal de largo con take a +2% y stop a -1%: el backtest sale exactamente en el take."""
    idx = pd.date_range("2025-01-01", periods=6, freq="h", tz="UTC")
    px = np.array([100, 100, 100.5, 101.2, 102.5, 102.5])
    op = np.r_[px[0], px[:-1]]
    df = pd.DataFrame({"open": op, "high": np.maximum(op, px) + 0.2, "low": np.minimum(op, px) - 0.2, "close": px}, index=idx)
    df.loc[idx[4], "high"] = 102.6
    prob = pd.Series([0.99, 0, 0, 0, 0, 0], index=idx, dtype=float)
    nan = pd.Series(np.nan, index=idx)
    levels = {"long_stop": pd.Series([99.0] + [np.nan] * 5, index=idx),
              "long_take": pd.Series([102.0] + [np.nan] * 5, index=idx),
              "short_stop": nan, "short_take": nan}
    c = copy.deepcopy(fcfg)
    c["strategy"]["enter_threshold"], c["strategy"]["exit_threshold"] = 0.5, 0.0
    c["costs"]["slippage"] = 0.0
    res = run_backtest(df, {"long": prob}, c, starting_quote=1000, kill_switch=False, levels=levels)
    tr = res["trades"]
    assert len(tr) == 1 and tr.iloc[0]["motivo"] == "take"
    assert tr.iloc[0]["precio_salida"] == pytest.approx(102.0)


def test_backtest_y_filtro(data, fcfg):
    res = backtest_channels(data, fcfg, ChannelParams(ctx_factor=4), starting_quote=10)
    g = gate(res, fcfg)
    assert set(res["signals"]) >= {"n_channels", "n_long_signals"}
    assert isinstance(g["passed"], bool) and len(g["checks"]) == 6
