import numpy as np
import pandas as pd
import pytest

from bot import live
from bot.backtest import run_backtest
from bot.broker import PaperBroker
from bot.features import WARMUP, build_features, triple_barrier_labels
from bot.model import predict_last, train_final, walk_forward
from bot.risk import RiskManager
from bot.strategy import Position, barrier_hit, decide

from conftest import FakeExchange


# ---------- features ----------
def test_features_have_no_lookahead(df):
    """Los indicadores en t no deben cambiar si se borran las velas posteriores a t."""
    full = build_features(df)
    for cut in (500, 1200, 2500):
        partial = build_features(df.iloc[:cut])
        pd.testing.assert_frame_equal(full.iloc[WARMUP:cut], partial.iloc[WARMUP:], check_freq=False)


def test_features_valid_after_warmup(df):
    f = build_features(df)
    assert f.iloc[WARMUP:].isna().sum().sum() == 0


def test_triple_barrier_labels(df):
    y = triple_barrier_labels(df, horizon=24, take_mult=3, stop_mult=2)
    assert y.iloc[-24:].isna().all()
    assert set(y.dropna().unique()) <= {0.0, 1.0}


def test_triple_barrier_take_hit():
    idx = pd.date_range("2024-01-01", periods=40, freq="h", tz="UTC")
    close = np.full(40, 100.0)
    d = pd.DataFrame({"open": close, "high": close + 0.5, "low": close - 0.5,
                      "close": close, "volume": 1.0}, index=idx)
    d.iloc[30, d.columns.get_loc("high")] = 200  # salto fuerte al alza
    y = triple_barrier_labels(d, horizon=5, take_mult=3, stop_mult=2)
    assert y.iloc[28] == 1 and y.iloc[20] == 0


# ---------- riesgo y estrategia ----------
def test_position_size_respects_risk_and_cap():
    r = RiskManager(0.01, 0.5, 0.03, 0.15, 10)
    qty = r.position_size(1000, 100, 98)          # riesgo 10 USDT / 2 por unidad = 5 unidades
    assert qty == pytest.approx(5)
    assert r.position_size(1000, 100, 99.9) == pytest.approx(5)  # tope 50% -> 500/100
    assert r.position_size(1000, 100, 102) == pytest.approx(5)  # corto: stop por encima del precio
    assert r.position_size(1000, 100, 100) == 0   # stop en el mismo precio
    assert r.position_size(1000, 100, 99.9, leverage=3) == pytest.approx(15)  # tope 50% de margen x3
    assert r.position_size(5, 100, 98) == 0       # por debajo del mínimo


def test_small_account_min_order_bump():
    r = RiskManager(0.01, 1.0, 0.03, 0.15, 5, min_order_bump=True, max_risk_if_bumped=0.03)
    assert r.position_size(10, 100, 98) * 100 == pytest.approx(5)          # justo llega a 5 USDT
    q = r.position_size(10, 100, 95)                                        # daría 2 USDT: se sube a ~5.1
    assert q * 100 == pytest.approx(5.1) and q * 5 <= 0.30                  # pérdida al stop ≤ 3% de 10
    assert r.position_size(10, 100, 90) == 0                                # subirla arriesgaría 0.51 > 0.30
    assert r.position_size(10, 100, 99, min_order=100) == 0                 # mínimo del exchange > capital
    strict = RiskManager(0.01, 1.0, 0.03, 0.15, 5)
    assert strict.position_size(10, 100, 95) == 0                           # sin el modo cuenta pequeña


def test_risk_limits():
    r = RiskManager(0.01, 0.5, 0.03, 0.15, 10)
    assert r.can_open(1000, 1000, 1000)[0]
    assert not r.can_open(960, 1000, 1000)[0]     # -4% en el día
    assert not r.can_open(840, 840, 1000)[0]      # -16% desde el máximo


def test_decide_and_barriers(cfg):
    assert decide({"long": 0.9}, Position(), cfg) == "enter_long"
    assert decide({"long": 0.2}, Position(), cfg) == "hold"
    p = Position(qty=1, entry=100, stop=95, take=110, bars_held=3)
    assert decide({"long": 0.1}, p, cfg) == "exit"
    p.bars_held = cfg["strategy"]["max_hold_bars"]
    assert decide({"long": 0.9}, p, cfg) == "exit"
    assert barrier_hit(p, low=94, high=111) == "stop"
    assert barrier_hit(p, low=96, high=111) == "take"


# ---------- modelo y backtest ----------
@pytest.mark.parametrize("kind", ["lightgbm", "random_forest", "logistic"])
def test_walk_forward_and_backtest(df, cfg, kind):
    cfg["model"]["type"] = kind
    if kind == "random_forest":
        cfg["model"]["random_forest"]["n_estimators"] = 30
    oos, folds = walk_forward(df, cfg)
    assert len(folds) == cfg["model"]["n_splits"]
    assert oos.dropna().between(0, 1).all()
    res = run_backtest(df, oos, cfg, starting_quote=1000)
    eq = res["equity"]
    assert (eq > 0).all()
    assert res["metrics"]["operaciones"] >= 0


def test_backtest_charges_fees(df, cfg):
    """Con una señal que entra y sale todo el tiempo, las comisiones deben comerse capital."""
    flip = pd.Series(np.where(np.arange(len(df)) % 2 == 0, 0.99, 0.0), index=df.index)
    cfg["risk"]["max_drawdown_pct"] = 0.99
    cfg["costs"]["slippage"] = 0.0
    finals = {}
    for fee in (0.0, 0.002):
        cfg["costs"]["fee"] = fee
        res = run_backtest(df.iloc[300:], flip.iloc[300:], cfg, starting_quote=1000)
        assert res["metrics"]["operaciones"] > 500
        finals[fee] = res["equity"].iloc[-1]
    assert finals[0.002] < finals[0.0]


def test_kill_switch_stops_trading(df, cfg):
    flip = pd.Series(np.where(np.arange(len(df)) % 2 == 0, 0.99, 0.0), index=df.index)
    cfg["costs"]["fee"] = 0.01
    res = run_backtest(df.iloc[300:], flip.iloc[300:], cfg, starting_quote=1000)
    assert res["metrics"]["kill_switch_activado"]
    assert res["metrics"]["bot"]["max_drawdown"] > -0.25


def test_train_and_predict(df, cfg):
    bundle = train_final(df, cfg)
    p = predict_last(bundle, df.iloc[-400:])
    assert 0 <= p["long"] <= 1 and p["short"] is None


# ---------- paper broker y bucle en vivo ----------
def test_paper_broker_round_trip(df, cfg):
    b = PaperBroker(cfg, FakeExchange(df))
    start = b.quote_free()
    fill = b.market_buy(0.0002)                    # ~6 USDT: cabe en 10 USD
    assert b.base_free() == pytest.approx(0.0002)
    b.market_sell(fill.filled)
    assert b.base_free() == 0
    assert b.quote_free() < start  # pagó comisiones + slippage


def test_live_step_dry_run(df, cfg, monkeypatch):
    train_final(df, cfg)
    fake = FakeExchange(df)
    monkeypatch.setattr(live, "make_broker", lambda c, m: PaperBroker(c, fake))
    cfg["strategy"]["enter_threshold"] = 0.0      # fuerza una compra
    bot = live.Bot(cfg, "dry-run", ignore_gate=True)
    bot.step()
    assert bot.state.pos.open
    assert bot.state.cash < cfg["dry_run"]["starting_quote"]

    # el precio cae por debajo del stop -> debe vender en el siguiente ciclo
    fake.price = bot.state.pos.stop * 0.99
    bot.step()
    assert not bot.state.pos.open
    assert bot.state.trades[-1]["motivo"] == "stop"

    bot._persist()
    again = live.Bot(cfg, "dry-run", ignore_gate=True)  # el estado sobrevive a un reinicio
    assert again.state.cash == pytest.approx(bot.state.cash)


# ---------- moneda por parámetro y modo auto ----------
def test_symbol_override_paths():
    from bot.config import load_config
    c = load_config(symbol="sol/usdt", capital=42)
    assert c["symbol"] == "SOL/USDT"
    assert "SOL-USDT" in c["paths"]["model_path"] and "SOL-USDT" in c["paths"]["state_path"]
    assert c["live"]["max_capital_quote"] == 42


def test_gate_blocks_entries_on_random_walk(df, cfg, monkeypatch):
    from bot.auto import fit_and_save
    bundle = fit_and_save(df, cfg)
    assert "gate" in bundle and isinstance(bundle["gate"]["passed"], bool)
    # Forzamos un modelo "no aprobado" y una señal de compra
    bundle["gate"]["passed"] = False
    import joblib
    joblib.dump(bundle, cfg["paths"]["model_path"])
    fake = FakeExchange(df)
    monkeypatch.setattr(live, "make_broker", lambda c, m: PaperBroker(c, fake))
    cfg["strategy"]["enter_threshold"] = 0.0
    bot = live.Bot(cfg, "dry-run")
    assert not bot.can_trade
    bot.step()
    assert not bot.state.pos.open                 # en observación no compra


def test_ignore_gate_not_allowed_live(df, cfg, monkeypatch):
    train_final(df, cfg)
    monkeypatch.setattr(live, "make_broker", lambda c, m: PaperBroker(c, FakeExchange(df)))
    bot = live.Bot(cfg, "live", ignore_gate=True)
    assert not bot.ignore_gate


def test_reconcile_after_manual_sale(df, cfg, monkeypatch):
    cfg["dry_run"]["starting_quote"] = 1000         # posición grande para poder vender la mitad
    train_final(df, cfg)
    fake = FakeExchange(df)
    monkeypatch.setattr(live, "make_broker", lambda c, m: PaperBroker(c, fake))
    cfg["strategy"]["enter_threshold"] = 0.0
    cfg["strategy"]["exit_threshold"] = -1.0
    bot = live.Bot(cfg, "dry-run", ignore_gate=True)
    bot.step()
    qty = bot.state.pos.qty
    assert qty > 0
    bot.broker.balances[bot.broker.base] = qty / 2   # "vendiste a mano" la mitad
    bot._reconcile(fake.price)
    assert bot.state.pos.qty == pytest.approx(qty / 2)
    bot.broker.balances[bot.broker.base] = 0.0       # y luego el resto
    bot._reconcile(fake.price)
    assert not bot.state.pos.open and bot.state.trades[-1]["motivo"] == "externa"


def test_auto_retrains_when_due(df, cfg, monkeypatch):
    from bot import auto
    bundle = train_final(df, cfg)
    monkeypatch.setattr(live, "make_broker", lambda c, m: PaperBroker(c, FakeExchange(df)))
    bot = live.Bot(cfg, "dry-run", auto=True)
    bot.bundle["trained_at"] = (pd.Timestamp.now(tz="UTC") - pd.Timedelta(days=30)).isoformat()
    new = dict(bundle, trained_at=pd.Timestamp.now(tz="UTC").isoformat(), gate={"passed": True})
    calls = []
    monkeypatch.setattr(auto, "learn", lambda c: calls.append(1) or new)
    bot._maybe_retrain()
    assert calls and bot.can_trade
    bot._maybe_retrain()                              # recién entrenado: no repite
    assert len(calls) == 1


def test_cambiar_capital_al_reiniciar(df, cfg, monkeypatch):
    cfg["dry_run"]["starting_quote"] = 1000         # saldo de la cuenta simulada
    cfg["live"]["max_capital_quote"] = 10
    train_final(df, cfg)
    monkeypatch.setattr(live, "make_broker", lambda c, m: PaperBroker(c, FakeExchange(df)))
    bot = live.Bot(cfg, "live")
    assert bot.state.cash == 10 and bot.state.capital == 10
    bot.state.cash, bot.state.peak_equity = 10.5, 10.6  # ganó 0.50
    bot.state.save(bot.state_path)

    cfg["live"]["max_capital_quote"] = 20
    again = live.Bot(cfg, "live")
    assert again.state.cash == pytest.approx(20.5)       # +10 de capital, conserva la ganancia
    assert again.state.peak_equity == pytest.approx(20.6) and again.state.capital == 20

    again.state.position = {**again.state.position, "qty": 1.0, "entry": 100.0}
    again.state.save(again.state_path)
    cfg["live"]["max_capital_quote"] = 50
    third = live.Bot(cfg, "live")                        # con posición abierta no se toca
    assert third.state.cash == pytest.approx(20.5) and third.state.capital == 20


def test_guardar_estado_con_archivo_bloqueado(tmp_path, monkeypatch):
    """Windows: si otro programa tiene el JSON abierto, el reemplazo falla un momento. No debe tumbar el bot."""
    import pathlib
    real = pathlib.Path.replace
    calls = {"n": 0}

    def flaky(self, target):
        calls["n"] += 1
        if calls["n"] <= 2:
            raise PermissionError(5, "Acceso denegado")
        return real(self, target)

    monkeypatch.setattr(pathlib.Path, "replace", flaky)
    st = live.State(cash=20.0)
    path = str(tmp_path / "s.json")
    assert st.save(path, wait=0) and live.State.load(path).cash == 20.0
    monkeypatch.setattr(pathlib.Path, "replace", lambda self, t: (_ for _ in ()).throw(PermissionError(5, "x")))
    assert st.save(path, tries=3, wait=0) is False      # avisa y sigue, sin excepción


def test_capital_tambien_para_el_filtro():
    from bot.config import load_config
    c = load_config("config.default.yaml", "DOGE/USDT", 20, "futures")
    assert c["live"]["max_capital_quote"] == 20 and c["dry_run"]["starting_quote"] == 20
