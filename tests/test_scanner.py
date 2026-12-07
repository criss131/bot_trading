import copy

import pandas as pd
import pytest

from bot import data as data_mod
from bot import scanner
from conftest import synthetic_ohlcv

NOW = pd.Timestamp.now(tz="UTC")

#                 base     vol 24h   bid/ask spread  días   atr scale  funding
COINS = {
    "BTC":      (900e6, 0.0001, 2000, 1.0, 0.0001),
    "ETH":      (500e6, 0.0001, 2000, 1.0, 0.0001),
    "USDC":     (800e6, 0.0001, 2000, 0.01, 0.0),   # stablecoin: se excluye
    "BTCUP":    (300e6, 0.0001, 2000, 1.0, 0.0),    # token apalancado: se excluye
    "NEWCOIN":  (200e6, 0.0001, 60, 1.0, 0.0001),   # muy nueva
    "WIDE":     (150e6, 0.0050, 2000, 1.0, 0.0001), # spread alto
    "HOT":      (120e6, 0.0001, 2000, 1.0, 0.0030), # funding extremo
    "SLEEPY":   (100e6, 0.0001, 2000, 0.05, 0.0001),# casi no se mueve
    "TINY":     (2e6, 0.0001, 2000, 1.0, 0.0001),   # poco volumen
}


class FakeScanExchange:
    def __init__(self, market):
        self.market_type = market
        self.markets = {}
        for b in COINS:
            sym = f"{b}/USDT" + (":USDT" if market == "futures" else "")
            self.markets[sym] = {"base": b, "quote": "USDT", "settle": "USDT" if market == "futures" else None,
                                 "spot": market == "spot", "swap": market == "futures",
                                 "linear": market == "futures", "active": True,
                                 "limits": {"cost": {"min": 5}}}
        self.ohlcv = synthetic_ohlcv(n=720, seed=1)

    def load_markets(self):
        return self.markets

    def parse8601(self, s):
        return int(pd.Timestamp(s).timestamp() * 1000)

    def fetch_tickers(self, params=None):
        out = {}
        for sym, m in self.markets.items():
            vol, spread, *_ = COINS[m["base"]]
            t = {"quoteVolume": vol, "last": 100.0, "percentage": 1.0}
            if self.market_type == "spot":
                t.update(bid=100 * (1 - spread / 2), ask=100 * (1 + spread / 2))
            out[sym] = t
        out["BTC/EUR"] = {"quoteVolume": 1e9}   # otra cotización: se ignora
        return out

    def fetch_bids_asks(self, syms):
        return {s: {"bid": 100 * (1 - COINS[self.markets[s]["base"]][1] / 2),
                    "ask": 100 * (1 + COINS[self.markets[s]["base"]][1] / 2)} for s in syms}

    def fetch_ohlcv(self, sym, tf, since=None, limit=500):
        base = self.markets[sym]["base"]
        if tf == "1d":
            first = NOW - pd.Timedelta(days=COINS[base][2])
            return [[int(first.timestamp() * 1000), 1, 1, 1, 1, 1]]
        src = self.ohlcv
        scale = COINS[base][3]           # escala los retornos logarítmicos: menos movimiento
        c0 = src["close"]
        c = c0.iloc[0] * (c0 / c0.iloc[0]) ** scale
        d = src.copy()
        for col in ("open", "high", "low"):
            d[col] = c * (src[col] / c0) ** scale
        d["close"] = c
        return [[int(ts.timestamp() * 1000), *row] for ts, row in zip(d.index, d.to_numpy())]

    def fetch_funding_rates(self, syms):
        return {s: {"fundingRate": COINS[self.markets[s]["base"]][4]} for s in syms}


@pytest.mark.parametrize("market", ["spot", "futures"])
def test_quick_scan_filters(cfg, market):
    cfg["futures"]["leverage"] = 2
    df = scanner.quick_scan(cfg, market, exchange=FakeScanExchange(market)).set_index("moneda")
    assert "USDC/USDT" not in df.index and "BTCUP/USDT" not in df.index and "BTC/EUR" not in df.index
    assert list(df.index[:2]) == ["BTC/USDT", "ETH/USDT"]          # ordenado por volumen
    assert df.loc["BTC/USDT", "factible"] and df.loc["ETH/USDT", "factible"]
    assert "muy nueva" in df.loc["NEWCOIN/USDT", "motivo"]
    assert "spread alto" in df.loc["WIDE/USDT", "motivo"]
    assert "volatilidad" in df.loc["SLEEPY/USDT", "motivo"]
    assert "poco volumen" in df.loc["TINY/USDT", "motivo"]
    if market == "futures":
        assert "funding extremo" in df.loc["HOT/USDT", "motivo"]
    else:
        assert df.loc["HOT/USDT", "factible"]


def test_min_order_vs_budget(cfg):
    cfg["live"]["max_capital_quote"] = 10           # presupuesto 10 × 50% = 5 USDT
    ex = FakeScanExchange("spot")
    for m in ex.markets.values():
        m["limits"]["cost"]["min"] = 100
    df = scanner.quick_scan(cfg, "spot", exchange=ex)
    assert not df["factible"].any() and df["motivo"].str.contains("orden mínima").all()


def test_full_scan_runs_model_on_feasible(cfg, monkeypatch):
    cfg["scanner"]["max_full_evaluations"] = 2
    quick = scanner.quick_scan(cfg, "spot", exchange=FakeScanExchange("spot"))
    seeds = iter(range(100))
    monkeypatch.setattr(data_mod, "download", lambda c, exchange=None: synthetic_ohlcv(n=4000, seed=next(seeds)))
    full = scanner.full_scan(cfg, quick, "spot")
    evaluated = full[full["filtro"].notna()]
    assert len(evaluated) == 2 and set(evaluated["filtro"]) <= {"aprobado", "no aprobado"}
    assert full.loc[~full["factible"], "filtro"].isna().all()   # las no factibles no se evalúan
    for _, r in evaluated.iterrows():                              # el porqué, en palabras
        assert (r["motivo_modelo"] == "—") == (r["filtro"] == "aprobado")
        if r["filtro"] == "no aprobado":
            assert any(w in r["motivo_modelo"] for w in ("AUC", "Sharpe", "operaciones", "caída", "pierde",
                                                          "liquidaciones"))
    assert "BTC/USDT" in scanner.format_scan(full)


def test_escaneo_guarda_avance(tmp_path, monkeypatch):
    """Si el escaneo completo se corta, lo ya evaluado queda guardado y el panel ve el avance."""
    import json
    import sys

    import pandas as pd
    import main
    from bot import scanner
    seen = []
    quick = pd.DataFrame([{"moneda": m, "factible": True, "motivo": "—", "escaneado": "2026-12-07T15:00+00:00",
                           "volumen_24h": 1e8, "atr_%": 2.0, "spread_%": 0.01, "historia_dias": 900, "ret_30d_%": 1.0}
                          for m in ("AAA/USDT", "BBB/USDT", "CCC/USDT")])
    monkeypatch.setattr(scanner, "quick_scan", lambda cfg, m: quick)
    fake_gate = {"auc": 0.6, "passed": True, "sides": ["long"], "reasons": [], "recent_return": 0.1,
                 "metrics": {"bot": {"sharpe": 1.0, "retorno_total": 0.2, "max_drawdown": -0.1}, "operaciones": 50}}
    monkeypatch.setattr("bot.data.download", lambda c: c["symbol"])

    def ev(data, c):
        prog = json.loads((tmp_path / "scan_futures.progress.json").read_text())
        part = pd.read_csv(tmp_path / "scan_futures.csv")
        seen.append((prog["hechas"], prog["moneda"], part["parcial"].dropna().iloc[0]))
        if data == "CCC/USDT":
            raise SystemExit("sin historia")
        return fake_gate

    monkeypatch.setattr("bot.auto.evaluate", ev)
    orig = main.load_config
    monkeypatch.setattr(main, "load_config", lambda *a, **k: (lambda c: (c["paths"].__setitem__("data_dir", str(tmp_path)), c)[1])(orig(*a, **k)))
    monkeypatch.setattr(sys, "argv", ["main.py", "scan", "--market", "futures", "--full"])
    main.main()
    assert seen == [(0, "AAA/USDT", "0/3"), (1, "BBB/USDT", "1/3"), (2, "CCC/USDT", "2/3")]
    final = pd.read_csv(tmp_path / "scan_futures.csv")
    assert not (tmp_path / "scan_futures.progress.json").exists()
    assert set(final["filtro"]) == {"aprobado", "error"} and "parcial" not in final or final["parcial"].isna().all()
