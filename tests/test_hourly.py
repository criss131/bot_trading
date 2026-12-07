"""Modo 'decidir cada hora': velas de 4h desfasadas armadas con velas de 1h."""
import copy

import numpy as np
import pandas as pd
import pytest

from bot import live
from bot.auto import evaluate, fit_and_save
from bot.broker import PaperBroker
from bot.config import hourly, symbol_tag
from bot.features import atr, rolling_bars
from bot.model import make_dataset, predict_last, stop_atr
from bot.strategy import Position

from conftest import FakeExchange, synthetic_ohlcv


@pytest.fixture
def d1():
    return synthetic_ohlcv(n=4000, seed=7)


@pytest.fixture
def hcfg(cfg):
    c = copy.deepcopy(cfg)
    c["market"], c["ccxt_symbol"] = "futures", "BTC/USDT:USDT"
    c["timeframe"] = "4h"
    c["strategy"]["hourly_decisions"] = True
    c["strategy"]["exit_threshold"] = 0.0
    return c


def test_offset_bars_match_official_4h(d1):
    official = d1.resample("4h").agg({"open": "first", "high": "max", "low": "min",
                                      "close": "last", "volume": "sum"})
    mine = rolling_bars(d1, 4, offset=3)
    mine.index = mine.index - pd.Timedelta(hours=3)           # índice = apertura de la vela de 4h
    common = mine.index.intersection(official.index)
    assert len(common) > 900
    pd.testing.assert_frame_equal(mine.loc[common], official.loc[common], check_freq=False)


def test_hourly_flag_and_tag(hcfg):
    assert hourly(hcfg) and symbol_tag(hcfg).endswith("_fut_rh")
    c = copy.deepcopy(hcfg); c["timeframe"] = "1h"
    assert not hourly(c)                                         # solo aplica con velas de 4h


def test_dataset_has_four_offsets(d1, hcfg):
    X, y = make_dataset(d1, hcfg, "long")
    flat = copy.deepcopy(hcfg); flat["strategy"]["hourly_decisions"] = False
    Xf, _ = make_dataset(rolling_bars(d1, 4, 3), flat, "long")
    assert X.index.is_unique and X.index.is_monotonic_increasing
    assert len(X) == pytest.approx(4 * len(Xf), rel=0.02)
    assert set(X.index.hour % 4) == {0, 1, 2, 3}
    # el ATR de stop es el de 4h (más grande que el de 1h), no el de la vela de 1h
    assert stop_atr(d1, hcfg).median() > 1.5 * atr(d1).median()


def test_evaluate_hourly(d1, hcfg):
    gate, res = evaluate(d1, hcfg, return_result=True)
    assert "passed" in gate and len(res["equity"]) > 1000          # backtest hora a hora
    tr = res["trades"]
    if len(tr):
        assert tr["velas"].max() <= hcfg["strategy"]["max_hold_bars"] * 4   # duración máxima en horas


def test_live_hourly_decides_each_hour(d1, hcfg, monkeypatch):
    bundle = fit_and_save(d1, hcfg)
    assert bundle["hourly"]
    p = predict_last(bundle, d1.iloc[-1000:])
    assert 0 <= p["long"] <= 1
    fake = FakeExchange(d1)
    monkeypatch.setattr(live, "make_broker", lambda c, m: PaperBroker(c, fake))
    hcfg["strategy"]["enter_threshold"] = 0.0
    bot = live.Bot(hcfg, "dry-run", ignore_gate=True)
    assert bot.dcfg["strategy"]["max_hold_bars"] == 96 and bot.tag.endswith("-FUT-H")
    monkeypatch.setattr(live, "predict_last", lambda b, d: {"long": 0.9, "short": 0.1})
    bot.step()
    pos = bot.state.pos
    assert pos.open
    a4 = float(atr(rolling_bars(d1, 4, int(d1.index[-1].hour % 4))).iloc[-1])
    assert abs(pos.entry - pos.stop) == pytest.approx(hcfg["strategy"]["atr_stop_mult"] * a4, rel=0.05)

    # una hora después: nueva decisión y la duración avanza 1 hora
    nxt = d1.index[-1] + pd.Timedelta(hours=1)
    row = d1.iloc[[-1]].copy(); row.index = [nxt]
    fake.df = pd.concat([d1, row])
    monkeypatch.setattr(pd.Timestamp, "now", classmethod(lambda cls, tz=None: (nxt + pd.Timedelta(minutes=61)).tz_convert(tz)))
    bot.step()
    assert bot.state.pos.bars_held == 1
