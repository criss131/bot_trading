"""Futuros: cortos, apalancamiento, liquidación, funding y flujo de órdenes con un exchange simulado."""
import copy

import numpy as np
import pandas as pd
import pytest

from bot import live
from bot.auto import evaluate, fit_and_save
from bot.backtest import run_backtest
from bot.broker import FuturesBroker, PaperBroker
from bot.config import load_config
from bot.features import triple_barrier_labels
from bot.model import predict_last
from bot.risk import liquidation_price, liquidation_safe
from bot.strategy import LONG, SHORT, Position, barrier_hit, barriers, decide

from conftest import FakeExchange


@pytest.fixture
def fcfg(cfg):
    c = copy.deepcopy(cfg)
    c["market"] = "futures"
    c["ccxt_symbol"] = "BTC/USDT:USDT"
    c["futures"]["leverage"] = 3
    return c


# ---------------------------------------------------------------- piezas
def test_config_caps_leverage(tmp_path):
    cfg_text = open("config.yaml", encoding="utf-8").read().replace("leverage: 2 ", "leverage: 9 ")
    p = tmp_path / "c.yaml"
    p.write_text(cfg_text, encoding="utf-8")
    with pytest.raises(SystemExit):
        load_config(p, market="futures")
    c = load_config(market="futures", symbol="eth/usdt")
    assert c["ccxt_symbol"] == "ETH/USDT:USDT" and c["paths"]["model_path"].endswith("_fut.joblib")


def test_short_labels_mirror_long():
    idx = pd.date_range("2024-01-01", periods=40, freq="h", tz="UTC")
    close = np.full(40, 100.0)
    d = pd.DataFrame({"open": close, "high": close + 0.5, "low": close - 0.5, "close": close,
                      "volume": 1.0}, index=idx)
    d.iloc[30, d.columns.get_loc("low")] = 50      # caída fuerte
    ys = triple_barrier_labels(d, 5, 3, 2, side=-1)
    yl = triple_barrier_labels(d, 5, 3, 2, side=1)
    assert ys.iloc[28] == 1 and yl.iloc[28] == 0


def test_liquidation_math():
    assert liquidation_price(100, LONG, 3, 0.005) == pytest.approx(67.17, abs=0.01)
    assert liquidation_price(100, SHORT, 3, 0.005) == pytest.approx(132.83, abs=0.01)
    assert liquidation_safe(100, 95, 67.17, 2.0)          # stop 5%, liq 33%
    assert not liquidation_safe(100, 80, 67.17, 2.0)      # stop 20%: liq demasiado cerca


def test_decide_long_short(fcfg):
    assert decide({"long": 0.2, "short": 0.9}, Position(), fcfg) == "enter_short"
    assert decide({"long": 0.70, "short": 0.68}, Position(), fcfg) == "hold"   # contradictorio
    short = Position(qty=1, entry=100, stop=105, take=90, side=SHORT)
    assert decide({"long": 0.9, "short": 0.1}, short, fcfg) == "exit"
    assert barrier_hit(short, low=99, high=106) == "stop"
    assert barrier_hit(short, low=89, high=101) == "take"
    assert barriers(100, 2, fcfg, SHORT) == (104, 106 - 12)


# ---------------------------------------------------------------- backtest
def test_futures_backtest_both_sides(df, fcfg):
    rng = np.random.default_rng(1)
    pl = pd.Series(rng.uniform(0, 1, len(df)), index=df.index)
    ps = pd.Series(rng.uniform(0, 1, len(df)), index=df.index)
    res = run_backtest(df.iloc[300:], {"long": pl.iloc[300:], "short": ps.iloc[300:]}, fcfg)
    lados = set(res["trades"]["lado"])
    assert lados == {"LARGO", "CORTO"}
    assert (res["equity"] > 0).all()
    assert res["metrics"]["apalancamiento"] == 3


def test_leverage_does_not_raise_risk_per_trade(df, fcfg):
    """Con dimensionamiento por riesgo, la pérdida por stop no cambia con el apalancamiento."""
    always = pd.Series(0.99, index=df.index)
    losses = {}
    for lev in (1, 3):
        c = copy.deepcopy(fcfg)
        c["futures"]["leverage"] = lev
        c["futures"]["funding_rate_8h"] = 0
        c["risk"]["max_position_pct"] = 1.0
        tr = run_backtest(df.iloc[300:], {"long": always.iloc[300:]}, c)["trades"]
        losses[lev] = tr.loc[tr["motivo"] == "stop", "pnl"].iloc[:5].mean()
    assert losses[3] == pytest.approx(losses[1], rel=0.35)


def test_gap_beyond_liquidation_is_liquidated(fcfg):
    idx = pd.date_range("2024-01-01", periods=400, freq="h", tz="UTC")
    close = np.full(400, 100.0) + np.sin(np.arange(400)) * 0.5
    d = pd.DataFrame({"open": close, "high": close + 1, "low": close - 1, "close": close,
                      "volume": 1.0}, index=idx)
    d.iloc[301:, :4] = 40.0          # gap de −60%: atraviesa stop y liquidación
    p = pd.Series(np.where(np.arange(400) == 300, 0.99, np.nan), index=idx)
    res = run_backtest(d, {"long": p}, fcfg)
    tr = res["trades"]
    assert tr["motivo"].iloc[0] == "liquidacion"
    margin = tr["qty"].iloc[0] * tr["entrada"].iloc[0] / 3
    assert -tr["pnl"].iloc[0] == pytest.approx(margin, rel=0.05)


def test_funding_costs_money(df, fcfg):
    always = pd.Series(0.99, index=df.index)
    finals = {}
    for rate in (0.0, 0.001):
        c = copy.deepcopy(fcfg)
        c["futures"]["funding_rate_8h"] = rate
        finals[rate] = run_backtest(df.iloc[300:], {"long": always.iloc[300:]}, c)["equity"].iloc[-1]
    assert finals[0.001] < finals[0.0]


def test_evaluate_futures_gate(df, fcfg):
    gate = evaluate(df, fcfg)
    assert gate["sides"][0] == "long" and set(gate["aucs"]) == {"long", "short"}
    assert any("Liquidaciones" in k for k in gate["checks"])


# ---------------------------------------------------------------- en vivo (dry-run)
def test_paper_futures_short_then_stop(df, fcfg, monkeypatch):
    bundle = fit_and_save(df, fcfg)
    assert set(bundle["models"]) == {"long", "short"}
    assert set(predict_last(bundle, df.iloc[-400:])) == {"long", "short"}
    fake = FakeExchange(df)
    monkeypatch.setattr(live, "make_broker", lambda c, m: PaperBroker(c, fake))
    fcfg["strategy"]["enter_threshold"] = 0.0
    bot = live.Bot(fcfg, "dry-run", ignore_gate=True)
    monkeypatch.setattr(live, "predict_last", lambda b, d: {"long": 0.1, "short": 0.9})
    bot.step()
    pos = bot.state.pos
    assert pos.open and pos.side == SHORT and pos.leverage == 3
    cash_open = bot.state.cash
    fake.price = pos.stop * 1.01                     # el precio sube: salta el stop del corto
    bot.step()
    assert not bot.state.pos.open
    t = bot.state.trades[-1]
    assert t["lado"] == "CORTO" and t["motivo"] == "stop" and t["pnl"] < 0
    assert bot.state.cash < cash_open


# ---------------------------------------------------------------- en vivo (exchange simulado)
class FakeFuturesExchange(FakeExchange):
    def __init__(self, df):
        super().__init__(df)
        self.pos = 0.0            # tamaño firmado
        self.orders = {}
        self.n = 0
        self.leverage = None
        self.margin_mode = None
        self.fail_protection = False

    def market(self, sym):
        return {"contractSize": 1, "limits": {"cost": {"min": 5}, "amount": {"min": 0.001}}}

    def amount_to_precision(self, sym, x):
        return f"{x:.3f}"

    def price_to_precision(self, sym, x):
        return f"{x:.2f}"

    def fetch_position_mode(self, sym):
        return {"hedged": False}

    def set_margin_mode(self, mode, sym):
        self.margin_mode = mode

    def set_leverage(self, lev, sym):
        self.leverage = lev

    def fetch_balance(self):
        return {"USDT": {"free": 10_000.0}}

    def fetch_positions(self, syms):
        if not self.pos:
            return []
        return [{"symbol": syms[0], "contracts": abs(self.pos), "side": "long" if self.pos > 0 else "short"}]

    def create_order(self, sym, typ, side, amount, price=None, params=None):
        params = params or {}
        self.n += 1
        oid = str(self.n)
        sign = 1 if side == "buy" else -1
        if "stopLossPrice" in params or "takeProfitPrice" in params:
            if self.fail_protection:
                raise Exception("rechazada")
            self.orders[oid] = {"params": params, "open": True}
            return {"id": oid}
        if params.get("reduceOnly"):
            amount = min(amount, abs(self.pos))
        self.pos += sign * amount
        return {"id": oid, "filled": amount, "average": self.price,
                "fees": [{"currency": "USDT", "cost": amount * self.price * 0.0005}]}

    def cancel_order(self, oid, sym, params=None):
        assert params == {"trigger": True}
        self.orders[oid]["open"] = False


def _futures_bot(df, fcfg, monkeypatch):
    fcfg["live"]["max_capital_quote"] = 1000      # el exchange simulado redondea a 0.001
    fit_and_save(df, fcfg)
    fx = FakeFuturesExchange(df)
    monkeypatch.setattr(live, "make_broker", lambda c, m: FuturesBroker(c, m, exchange=fx))
    fcfg["strategy"]["enter_threshold"] = 0.0
    bot = live.Bot(fcfg, "testnet", ignore_gate=True)
    monkeypatch.setattr(live, "predict_last", lambda b, d: {"long": 0.9, "short": 0.1})
    return bot, fx


def test_exchange_stops_and_close(df, fcfg, monkeypatch):
    bot, fx = _futures_bot(df, fcfg, monkeypatch)
    assert fx.leverage == 3 and fx.margin_mode == "isolated"
    bot.step()
    pos = bot.state.pos
    assert pos.open and pos.side == LONG and fx.pos == pytest.approx(round(pos.qty, 3))
    stop_o, take_o = fx.orders[pos.stop_id], fx.orders[pos.take_id]
    assert stop_o["params"]["reduceOnly"] and "stopLossPrice" in stop_o["params"]
    assert "takeProfitPrice" in take_o["params"]
    bot._close("panic")
    assert fx.pos == pytest.approx(0) and not bot.state.pos.open
    assert not stop_o["open"] and not take_o["open"]          # protecciones canceladas


def test_reconcile_when_exchange_stop_fires(df, fcfg, monkeypatch):
    bot, fx = _futures_bot(df, fcfg, monkeypatch)
    bot.step()
    pos = bot.state.pos
    fx.pos = 0.0                                   # el exchange ejecutó el stop
    fx.price = pos.stop * 0.999
    bot._reconcile(fx.price)
    t = bot.state.trades[-1]
    assert not bot.state.pos.open and t["motivo"].startswith("stop (exchange)") and t["pnl"] < 0
    assert not fx.orders[pos.take_id]["open"]      # el take sobrante se canceló


def test_position_closed_if_stop_cannot_be_placed(df, fcfg, monkeypatch):
    bot, fx = _futures_bot(df, fcfg, monkeypatch)
    fx.fail_protection = True
    bot.step()
    assert not bot.state.pos.open and fx.pos == pytest.approx(0)
    assert bot.state.trades[-1]["motivo"] == "sin_stop"


def test_foreign_position_blocks_entry(df, fcfg, monkeypatch):
    bot, fx = _futures_bot(df, fcfg, monkeypatch)
    fx.pos = 0.5                                   # posición manual del usuario en la misma moneda
    bot.step()
    assert not bot.state.pos.open


def test_min_amount_blocks_tiny_account(df, fcfg, monkeypatch):
    """Con 10 USD no se puede abrir BTC en futuros: la cantidad mínima (0.001) vale ~30 USD aquí."""
    bot, fx = _futures_bot(df, fcfg, monkeypatch)
    bot.state.cash = bot.state.peak_equity = bot.state.day_start_equity = 10.0
    assert bot.broker.min_cost(fx.price) == pytest.approx(0.001 * fx.price)
    bot.step()
    assert not bot.state.pos.open and fx.pos == 0


def test_api_domain_rewrite(fcfg):
    import ccxt
    from bot.broker import apply_api_domain
    ex = ccxt.binance()
    apply_api_domain(ex, {**fcfg, "api_domain": "binance.bh"})
    assert ex.urls["api"]["fapiPrivate"].startswith("https://fapi.binance.bh/")
    assert ex.urls["api"]["sapi"].startswith("https://api.binance.bh/")
    ex2 = ccxt.binance()
    apply_api_domain(ex2, {**fcfg, "api_domain": "binance.com"})
    assert ex2.urls["api"]["fapiPrivate"].startswith("https://fapi.binance.com/")


def test_orden_con_error_pero_ejecutada_se_adopta(df, fcfg, monkeypatch):
    """Se corta la conexión justo al enviar la orden, pero Binance sí la ejecutó: no debe quedar sin stop."""
    import ccxt
    bot, fx = _futures_bot(df, fcfg, monkeypatch)
    monkeypatch.setattr(live.time, "sleep", lambda s: None)
    real = fx.create_order

    def cut(sym, typ, side, amount, price=None, params=None):
        out = real(sym, typ, side, amount, price, params)
        if not (params or {}).get("reduceOnly") and "stopLossPrice" not in (params or {}):
            raise ccxt.NetworkError("se cortó la conexión")
        return out

    fx.create_order = cut
    bot.step()
    pos = bot.state.pos
    assert pos.open and pos.qty == pytest.approx(fx.pos) and pos.stop_id and pos.take_id
    assert fx.orders[pos.stop_id]["open"]


def test_orden_con_error_y_no_ejecutada(df, fcfg, monkeypatch):
    import ccxt
    bot, fx = _futures_bot(df, fcfg, monkeypatch)
    monkeypatch.setattr(live.time, "sleep", lambda s: None)
    fx.create_order = lambda *a, **k: (_ for _ in ()).throw(ccxt.InsufficientFunds("sin margen"))
    with pytest.raises(ccxt.InsufficientFunds):
        bot.step()
    assert not bot.state.pos.open and fx.pos == 0


def test_reintenta_stop_si_falla_el_cierre(df, fcfg, monkeypatch):
    """Si no se pudo poner el stop NI cerrar, en el siguiente ciclo se vuelve a intentar poner el stop."""
    import ccxt
    bot, fx = _futures_bot(df, fcfg, monkeypatch)
    fx.fail_protection = True
    monkeypatch.setattr(bot, "_close_futures", lambda r: (_ for _ in ()).throw(ccxt.NetworkError("caída")))
    with pytest.raises(ccxt.NetworkError):
        bot.step()
    assert bot.state.pos.open and bot.state.pos.stop_id is None
    fx.fail_protection = False
    bot._ensure_protection()
    assert bot.state.pos.stop_id and fx.orders[bot.state.pos.stop_id]["open"]



def test_apalancamiento_hasta_8x(fcfg):
    c = load_config(market="futures", symbol="eth/usdt", lev=8)
    from bot.config import leverage
    assert leverage(c) == 8
    with pytest.raises(SystemExit):
        load_config(market="futures", symbol="eth/usdt", lev=9)
    liq = liquidation_price(100, LONG, 8, 0.005)
    assert 87 < liq < 89                                    # ~12% por debajo a 8x


def test_niveles_si_entrara_ahora(df, fcfg, monkeypatch):
    """En cada decisión (y en cada ciclo con el precio nuevo) el estado trae stop/take y ganancia/pérdida máx."""
    bot, fx = _futures_bot(df, fcfg, monkeypatch)
    monkeypatch.setattr(live, "predict_last", lambda b, d, bars_ready=False: {"long": 0.30, "short": 0.10})
    for c in (bot.cfg, bot.dcfg):
        c["strategy"]["enter_threshold"] = 0.52
    bot.step()
    lv = bot.state.niveles
    assert lv and {"largo", "corto"} <= set(lv)
    L, S = lv["largo"], lv["corto"]
    px = lv["precio"]
    assert L["stop"] < px < L["take"] and S["take"] < px < S["stop"]
    assert L["gana"] > 0 and L["pierde"] > 0 and L["gana"] > L["pierde"]          # take 3 ATR vs stop 2 ATR
    assert L["pierde_pct"] == pytest.approx(L["pierde"] / bot.equity(px) * 100, rel=0.01)
    assert "no entraría" in L["nota"] and not bot.state.pos.open
    txt = bot._levels_text(lv)
    assert "ganancia máx" in txt and "pérdida máx" in txt
    import pandas as pd2
    from bot.config import ROOT, symbol_tag
    hist = ROOT / "logs" / f"{symbol_tag(bot.cfg)}_niveles.csv"
    h = pd2.read_csv(hist)
    assert {"largo_stop", "corto_take", "largo_gana", "corto_pierde"} <= set(h.columns) and len(h) >= 1
    hist.unlink()
    # siguiente ciclo sin vela nueva: se recalcula con el precio de ese momento
    monkeypatch.setattr(bot.broker, "last_price", lambda: px * 1.01)
    bot.step()
    assert bot.state.niveles["precio"] == pytest.approx(px * 1.01)
    assert bot.state.niveles["largo"]["stop"] == pytest.approx(L["stop"] + px * 0.01, rel=1e-6)   # mismo ATR


def test_explanation_in_gate(df, fcfg):
    from bot.explain import as_markdown, as_text
    gate = evaluate(df, fcfg)
    e = gate["explicacion"]
    assert e["veredicto"].startswith("Aprobado" if gate["passed"] else "No aprobado")
    assert "días probados" in e["resumen"] and e["que_hacer"]
    assert "Qué hacer" in as_text(e) and "**Por qué**" in as_markdown(e) or not e["causas"]


def test_explanation_approved_and_losing_cases(fcfg):
    from bot.explain import explain
    idx = pd.date_range("2023-01-01", periods=800, freq="D", tz="UTC")
    res = {"equity": pd.Series(np.linspace(20, 30, 800), index=idx)}

    def metrics(ret, bh, wr, n, short_ops):
        return {"bot": {"retorno_total": ret, "cagr": 0.2, "sharpe": 1.2, "max_drawdown": -0.1},
                "buy_hold": {"retorno_total": bh, "cagr": 0.5, "sharpe": 0.8, "max_drawdown": -0.6},
                "operaciones": n, "win_rate": wr, "salidas": {"stop": n // 2, "take": n // 2, "tiempo": 0},
                "por_lado": {"LARGO": {"ops": n - short_ops, "pnl": 3.0, "win_rate": wr},
                             "CORTO": {"ops": short_ops, "pnl": -2.0 if ret <= 0 else 1.0, "win_rate": wr}},
                "saltadas_por_liquidacion": 0}
    ok = explain({"passed": True, "auc": 0.56, "aucs": {"long": 0.56, "short": 0.55}, "sides": ["long", "short"],
                  "recent_return": 0.05}, {**res, "metrics": metrics(0.5, 0.9, 0.5, 200, 50)}, fcfg)
    assert ok["veredicto"].startswith("Aprobado") and "dry-run" in ok["que_hacer"]
    assert any("Comprar y mantener" in c for c in ok["causas"])
    bad = explain({"passed": False, "auc": 0.55, "aucs": {"long": 0.55, "short": 0.55}, "sides": ["long", "short"],
                   "recent_return": -0.05}, {**res, "metrics": metrics(-0.2, 2.0, 0.3, 120, 90)}, fcfg)
    txt = " ".join(bad["causas"])
    assert "contra de la tendencia" in txt and "Solo ganaron los largos" in txt
