"""Decidir cada N minutos (60, 30, 15, 5) con velas de 4h desfasadas."""
import copy

import pandas as pd
import pytest

from bot import live, panel_utils as pu
from bot.auto import evaluate, fit_and_save
from bot.broker import PaperBroker
from bot.config import base_timeframe, decision_minutes, roll_n, symbol_tag
from bot.features import atr, bar_slot, rolling_bars
from bot.model import make_dataset, predict_last

from conftest import FakeExchange, synthetic_ohlcv


@pytest.fixture
def d5():
    return synthetic_ohlcv(n=48 * 420, seed=11, freq="5min")


@pytest.fixture
def c5(cfg):
    c = copy.deepcopy(cfg)
    c["market"], c["ccxt_symbol"] = "futures", "BTC/USDT:USDT"
    c["timeframe"] = "4h"
    c["strategy"]["decision_minutes"] = 5
    c["strategy"]["exit_threshold"] = 0.0
    c["dry_run"]["starting_quote"] = 1000
    return c


def test_config_y_nombres(cfg):
    c = copy.deepcopy(cfg); c["timeframe"] = "4h"
    assert decision_minutes(c) == 0
    c["strategy"]["hourly_decisions"] = True                     # config vieja: cada hora
    assert decision_minutes(c) == 60 and symbol_tag(c).endswith("_rh")
    for dm, n, tf, suf in ((30, 8, "30m", "_r30m"), (5, 48, "5m", "_r5m"), (240, 1, "4h", "")):
        c["strategy"]["decision_minutes"] = dm
        assert (decision_minutes(c) == (0 if dm == 240 else dm) and roll_n(c) == n and base_timeframe(c) == tf
                and symbol_tag(c).endswith("_4h" + suf))
    c["strategy"]["decision_minutes"] = 7
    with pytest.raises(SystemExit):
        decision_minutes(c)
    c["timeframe"] = "1h"; c["strategy"]["decision_minutes"] = 5
    assert decision_minutes(c) == 5 and roll_n(c) == 12           # ahora sirve con cualquier vela
    c["strategy"]["decision_minutes"] = 60
    assert decision_minutes(c) == 0                               # decidir cada 1h con velas de 1h = al cierre


def test_velas_de_5m_arman_las_oficiales_de_4h(d5):
    official = d5.resample("4h").agg({"open": "first", "high": "max", "low": "min", "close": "last", "volume": "sum"})
    mine = rolling_bars(d5, 48, offset=47)
    mine.index = mine.index - pd.Timedelta(minutes=235)
    common = mine.index.intersection(official.index)
    assert len(common) > 400
    pd.testing.assert_frame_equal(mine.loc[common], official.loc[common], check_freq=False, check_exact=False)


def test_dataset_48_desfases(d5, c5):
    X, y = make_dataset(d5, c5, "long")
    assert X.index.is_unique and X.index.is_monotonic_increasing
    assert set(bar_slot(X.index, 48, 5)) == set(range(48))


def test_bot_decide_cada_5_minutos(d5, c5, monkeypatch):
    gate, res = evaluate(d5, c5, return_result=True)
    assert len(res["equity"]) > 5000
    bundle = fit_and_save(d5, c5)
    assert bundle["decision_minutes"] == 5 and bundle["roll_n"] == 48
    assert 0 <= predict_last(bundle, d5.iloc[-12000:])["long"] <= 1

    fake = FakeExchange(d5)
    monkeypatch.setattr(live, "make_broker", lambda c, m: PaperBroker(c, fake))
    c5["strategy"]["enter_threshold"] = 0.0
    bot = live.Bot(c5, "dry-run", ignore_gate=True)
    assert bot.tag.endswith("-FUT-M5") and bot.dcfg["strategy"]["max_hold_bars"] == 24 * 48
    monkeypatch.setattr(live, "predict_last", lambda b, d: {"long": 0.9, "short": 0.1})
    monkeypatch.setattr(pd.Timestamp, "now", classmethod(
        lambda cls, tz=None: (d5.index[-1] + pd.Timedelta(minutes=6)).tz_convert(tz)))
    bot.step()
    pos = bot.state.pos
    assert pos.open
    slot = int(bar_slot(d5.index[-1:], 48, 5)[0])
    a4 = float(atr(rolling_bars(d5, 48, slot)).iloc[-1])          # ATR de la vela de 4h, no de la de 5m
    assert abs(pos.entry - pos.stop) == pytest.approx(c5["strategy"]["atr_stop_mult"] * a4, rel=0.05)

    # 5 minutos después: nueva decisión, la historia se completa sin volver a bajarla toda
    nxt = d5.index[-1] + pd.Timedelta(minutes=5)
    row = d5.iloc[[-1]].copy(); row.index = [nxt]
    fake.df = pd.concat([d5, row])
    monkeypatch.setattr(pd.Timestamp, "now", classmethod(lambda cls, tz=None: (nxt + pd.Timedelta(minutes=6)).tz_convert(tz)))
    bot.step()
    assert bot.state.pos.bars_held == 1 and bot._hist.index[-1] == nxt


def test_panel_por_bot(cfg):
    c = copy.deepcopy(cfg); c["timeframe"] = "4h"
    tag = pu.tag_for(c, "eth/usdt", "futures", decision=5)
    assert tag.endswith("_4h_fut_r5m") and pu.decision_of_tag(tag) == 300
    assert pu.control_from_tag(tag) == "ETH-USDT-FUT-M5"
    assert pu.control_from_tag(pu.tag_for(c, "eth/usdt", "futures", decision=60)) == "ETH-USDT-FUT-H"
    assert pu.base_of_tag(tag) == pu.tag_for(c, "eth/usdt", "futures", decision=240)
    t15 = pu.tag_for(c, "eth/usdt", "futures", decision="15s", timeframe="1h")
    assert t15.endswith("_1h_fut_r15s") and pu.decision_of_tag(t15) == 15
    assert pu.control_from_tag(t15) == "ETH-USDT-FUT-S15" and pu.timeframe_of_tag(t15) == "1h"
    assert pu.decision_options("1h")[:3] == ["cierre", "30m", "15m"] and "15s" in pu.decision_options("1h")
    assert "4h" not in pu.decision_options("4h") and "1h" in pu.decision_options("1d")


def test_velas_y_limites(cfg):
    from bot.config import load_config
    with pytest.raises(SystemExit):
        load_config("config.default.yaml", "DOGE/USDT", 20, "futures", timeframe="1w")
    with pytest.raises(SystemExit):
        load_config("config.default.yaml", "DOGE/USDT", 20, "futures", decision="7m", timeframe="1h")
    with pytest.raises(SystemExit):
        load_config("config.default.yaml", "DOGE/USDT", 20, "futures", decision="10s", timeframe="1h")
    d = load_config("config.default.yaml", "DOGE/USDT", 20, "futures", decision="1h", timeframe="1d")
    assert d["history_days"] >= 2000 and roll_n(d) == 24 and symbol_tag(d).endswith("_1d_fut_rh")
    q = load_config("config.default.yaml", "DOGE/USDT", 20, "futures", decision="15s", timeframe="4h")
    assert base_timeframe(q) == "5m" and roll_n(q) == 48          # se evalúa con velas de 5m


def test_bot_decide_cada_15_segundos(d5, c5, monkeypatch):
    """Cada 15 s: la última vela de 4h termina AHORA (velas de 1m + la que está en curso)."""
    c5["strategy"].pop("decision_minutes", None)
    c5["strategy"]["decide_every"] = "15s"
    fit_and_save(d5, c5)
    fake = FakeExchange(d5)
    d1m = synthetic_ohlcv(n=400, seed=2, freq="1min", end=d5.index[-1] + pd.Timedelta(minutes=7))
    real = fake.fetch_ohlcv
    fake.fetch_ohlcv = lambda sym, tf, since=None, limit=500: (
        [[int(ts.timestamp() * 1000), *row] for ts, row in zip(d1m.index[-limit:], d1m.iloc[-limit:].to_numpy())]
        if tf == "1m" else real(sym, tf, since, limit))
    monkeypatch.setattr(live, "make_broker", lambda c, m: PaperBroker(c, fake))
    bot = live.Bot(c5, "dry-run", ignore_gate=True)
    assert bot.sub and bot.tag.endswith("-FUT-S15") and bot.dsec == 15
    seen = []
    monkeypatch.setattr(live, "predict_last", lambda b, d, bars_ready=False: (seen.append((d, bars_ready)) or
                                                                              {"long": 0.1, "short": 0.1}))
    now = d1m.index[-1] + pd.Timedelta(seconds=20)
    monkeypatch.setattr(pd.Timestamp, "now", classmethod(lambda cls, tz=None: now.tz_convert(tz)))
    bot.step()
    bars, ready = seen[-1]
    assert ready and bars.index[-1] == d1m.index[-1]               # la vela termina en el minuto en curso
    assert bars["close"].iloc[-1] == pytest.approx(d1m["close"].iloc[-1])
    assert (bars.index[-1] - bars.index[-2]) <= pd.Timedelta(hours=4, minutes=5)
    bot.step()                                                     # no han pasado 15 s: no vuelve a decidir
    assert len(seen) == 1
    bot._last_decision -= 15
    bot.step()
    assert len(seen) == 2


def test_comparar(monkeypatch, capsys):
    from bot import compare as cmp
    from bot.config import base_timeframe

    def fake_download(c):
        freq = {"4h": "4h", "1h": "h", "30m": "30min"}[base_timeframe(c)]
        n = {"4h": 900, "1h": 3600, "30m": 7200}[base_timeframe(c)]
        return synthetic_ohlcv(n=n, seed=5, freq=freq)

    monkeypatch.setattr(cmp, "download", fake_download)
    out = cmp.compare("config.default.yaml", ["BTC/USDT"], ["cierre", "1h", 30], capital=1000, market="futures",
                      timeframe="4h")
    rows = out["BTC/USDT"]
    assert set(rows) == {0, 3600, 1800} and all("sharpe2" in r for r in rows.values())
    txt = capsys.readouterr().out
    assert "decide cada" in txt and "costos normales" in txt


def test_modelos_viejos_siguen_sirviendo(d5, c5, monkeypatch):
    """Bots entrenados antes de este cambio (sin decision_seconds en el modelo) arrancan sin reentrenar."""
    import joblib
    from bot.model import train_final
    h = copy.deepcopy(c5); h["strategy"].pop("decision_minutes"); h["strategy"]["hourly_decisions"] = True
    d1 = synthetic_ohlcv(n=3000, seed=4)
    b = train_final(d1, h)
    for k in ("decision_seconds", "decision_minutes", "roll_n"):
        b.pop(k, None)
    joblib.dump(b, h["paths"]["model_path"])
    monkeypatch.setattr(live, "make_broker", lambda c, m: PaperBroker(c, FakeExchange(d1)))
    bot = live.Bot(h, "dry-run", ignore_gate=True)
    assert bot.dsec == 3600 and bot.tag.endswith("-FUT-H")
