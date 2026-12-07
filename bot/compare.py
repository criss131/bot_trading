"""Compara cada cuánto decidir (4 h, 1 h, 30 min, 5 min...) con velas de 4h, moneda por moneda.

Para cada opción: baja sus velas base, entrena con walk-forward, hace el backtest fuera de muestra con
costos normales y con costos dobles, y le aplica el filtro de calidad. No opera.
"""
from __future__ import annotations

import copy
import logging
import time

from .auto import evaluate
from .config import decision_label, decision_seconds, load_config, seconds_label
from .data import download

log = logging.getLogger("bot")


def _one(cfg: dict) -> dict:
    df = download(cfg)
    quiet = log.level
    log.setLevel(logging.WARNING)            # sin el detalle de cada bloque del walk-forward
    try:
        g1, r1 = evaluate(df, cfg, return_result=True)
        c2 = copy.deepcopy(cfg)
        c2["futures"]["fee"] *= 2
        c2["costs"]["fee"] *= 2
        c2["costs"]["slippage"] *= 2
        g2, _ = evaluate(df, c2, return_result=True, precomputed=(r1["oos"], r1["aucs"]))
    finally:
        log.setLevel(quiet)
    m1, m2 = g1["metrics"], g2["metrics"]
    return {"ret": m1["bot"]["retorno_total"], "sharpe": m1["bot"]["sharpe"], "dd": m1["bot"]["max_drawdown"],
            "ops": m1["operaciones"], "d90": g1["recent_return"], "ok": g1["passed"],
            "sharpe2": m2["bot"]["sharpe"], "ret2": m2["bot"]["retorno_total"], "ok2": g2["passed"],
            "desde": r1["equity"].index[0]}


def compare(config_path: str, symbols: list[str], decisions: list, capital: float | None = None,
            market: str | None = None, timeframe: str | None = None) -> dict:
    out = {}
    for sym in symbols:
        rows, current = {}, None
        for dm in decisions:
            current = decision_seconds(load_config(config_path, sym, capital, market, timeframe=timeframe))
            try:
                c = load_config(config_path, sym, capital, market, decision=dm, timeframe=timeframe)
            except SystemExit as e:
                print(f"\n>>> {sym}: decidir cada {dm}: {e}", flush=True)
                continue
            dm = decision_seconds(c)
            label = decision_label(dm)
            print(f"\n>>> {c['symbol']}: {label} (bajando velas y entrenando...)", flush=True)
            t = time.time()
            try:
                rows[dm] = _one(c)
                print(f"    listo en {time.time() - t:.0f} s", flush=True)
            except SystemExit as e:
                print(f"    no se pudo: {e}", flush=True)
        out[sym] = rows
        _print_table(sym, rows, current)
    return out


def _name(sec: int) -> str:
    return "al cierre" if not sec else seconds_label(sec)


def _print_table(sym: str, rows: dict, current: int) -> None:
    print(f"\n=== {sym} — ¿cada cuánto decidir? (costos normales | costos dobles) ===")
    print(f"{'decide cada':16s} {'retorno':>8s} {'Sharpe':>6s} {'caída máx':>9s} {'ops':>5s} {'últ.90d':>8s} "
          f"{'filtro':>10s} | {'retorno x2':>10s} {'Sharpe x2':>9s} {'filtro x2':>10s}")
    for dm, r in rows.items():
        tag = " (actual)" if dm == current else ""
        print(f"{_name(dm) + tag:16s} {r['ret']:>+8.1%} {r['sharpe']:>6.2f} {r['dd']:>9.1%} {r['ops']:>5d} "
              f"{r['d90']:>+8.1%} {'APROBADO' if r['ok'] else 'no aprueba':>10s} | {r['ret2']:>+10.1%} "
              f"{r['sharpe2']:>9.2f} {'APROBADO' if r['ok2'] else 'no aprueba':>10s}")
    good = {dm: r for dm, r in rows.items() if r["ok"] and r["ok2"]}
    if not good:
        print("→ Ninguna opción aprueba también con costos dobles: no operaría esta moneda.")
        return
    best = max(good, key=lambda d: good[d]["sharpe2"])
    cur = rows.get(current)
    if cur is not None and best != current and good[best]["sharpe2"] < cur["sharpe2"] + 0.2:
        print(f"→ {_name(best)} sale un poco mejor, pero la diferencia es pequeña (puede ser suerte): "
              f"me quedaría con la actual.")
    else:
        print(f"→ Mejor con costos dobles: decidir cada {_name(best)} (Sharpe {good[best]['sharpe2']:.2f}).")
