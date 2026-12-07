"""Aprendizaje automático por moneda: validar → descargar → evaluar → entrenar.

El modelo se guarda junto con el resultado del "filtro de calidad" (gate).
Si el backtest fuera de muestra no lo supera, el bot no abre posiciones con ese modelo.
En futuros, el modelo de cortos solo se usa si por sí solo muestra señal (AUC mínimo);
si no, el bot opera solo largos.
"""
from __future__ import annotations

import logging

import joblib
import numpy as np
import pandas as pd

from .backtest import format_report, run_backtest
import copy

from .config import decision_label, decision_minutes, decision_seconds, hourly, leverage, roll_n, sub_interval
from .data import download, public_exchange
from .model import sides_for, stop_atr, train_final, walk_forward

log = logging.getLogger("bot")


def check_symbol(cfg: dict, exchange=None) -> None:
    """Verifica que la moneda exista en el mercado elegido, esté activa y tenga liquidez."""
    market = cfg.get("market", "spot")
    ex = exchange or public_exchange(cfg["exchange"], market)
    ex.load_markets()
    sym = cfg.get("ccxt_symbol", cfg["symbol"])
    if sym not in ex.markets:
        where = "futuros perpetuos" if market == "futures" else "spot"
        raise SystemExit(f"{cfg['symbol']} no existe en {where} de {cfg['exchange']}.")
    m = ex.markets[sym]
    if m.get("active") is False:
        raise SystemExit(f"{cfg['symbol']} no está activo.")
    if market == "futures" and not (m.get("swap") and m.get("linear")):
        raise SystemExit(f"{sym} no es un perpetuo lineal (margen en USDT).")
    vol = float(ex.fetch_ticker(sym).get("quoteVolume") or 0)
    min_vol = cfg["auto"]["min_quote_volume_24h"]
    if vol < min_vol:
        raise SystemExit(f"{cfg['symbol']}: volumen 24h {vol:,.0f} < mínimo {min_vol:,.0f}. "
                         "Moneda poco líquida: el slippage real se comería las ganancias.")
    log.info("%s (%s) OK | volumen 24h: %s", cfg["symbol"], market, f"{vol:,.0f}")


def _mode_text(cfg: dict) -> str:
    if not hourly(cfg):
        return ""
    txt = ", " + decision_label(decision_seconds(cfg))
    if sub_interval(cfg):
        txt += f"; el backtest decide cada {decision_minutes(cfg)} min (lo más fino que se puede probar)"
    return txt


def evaluate(df: pd.DataFrame, cfg: dict, return_result: bool = False, precomputed: tuple | None = None):
    """Walk-forward por lado + backtest fuera de muestra + filtro de calidad.

    precomputed=(oos, aucs) de una evaluación anterior: reusa las predicciones y solo rehace el backtest
    (p. ej. para probar con costos dobles sin reentrenar).
    """
    g = cfg["auto"]["gate"]
    if precomputed is not None:
        oos, aucs = precomputed
    else:
        oos, aucs = {}, {}
        for side in sides_for(cfg):
            oos[side], folds = walk_forward(df, cfg, side)
            aucs[side] = float(np.nanmean([f["auc"] for f in folds]))

    sides = ["long"]
    if "short" in aucs:
        if aucs["short"] >= g["min_auc"]:
            sides.append("short")
        else:
            log.info("Modelo de cortos sin señal (AUC %.3f < %.2f): se operarán solo largos.",
                     aucs["short"], g["min_auc"])
    # Para EVALUAR se recorre todo el periodo sin kill switch: si no, la primera mala racha corta el
    # backtest y el modelo se juzga solo con sus primeras semanas. El riesgo lo mide el drawdown.
    bt_cfg, atr_s = cfg, stop_atr(df, cfg)
    if hourly(cfg):  # decide cada hora / 30 / 5 min: la duración máxima se cuenta en velas base (24×4h = 96 h)
        bt_cfg = copy.deepcopy(cfg)
        bt_cfg["strategy"]["max_hold_bars"] = cfg["strategy"]["max_hold_bars"] * roll_n(cfg)
    res = run_backtest(df, {s: oos[s] for s in sides}, bt_cfg,
                       starting_quote=cfg["dry_run"]["starting_quote"], kill_switch=False, atr_series=atr_s)
    m = res["metrics"]
    auc = aucs["long"]
    eq = res["equity"]
    days = g.get("recent_days", 90)
    recent = eq[eq.index >= eq.index[-1] - pd.Timedelta(days=days)]
    recent_ret = float(recent.iloc[-1] / recent.iloc[0] - 1) if len(recent) > 1 else 0.0
    m["retorno_reciente"] = recent_ret
    checks = {
        f"AUC largos {auc:.3f} >= {g['min_auc']}": auc >= g["min_auc"],
        f"Sharpe {m['bot']['sharpe']:.2f} >= {g['min_sharpe']}": m["bot"]["sharpe"] >= g["min_sharpe"],
        f"Operaciones {m['operaciones']} >= {g['min_trades']}": m["operaciones"] >= g["min_trades"],
        f"Max drawdown {m['bot']['max_drawdown']:.1%} >= {g['max_drawdown']:.0%}":
            m["bot"]["max_drawdown"] >= g["max_drawdown"],
        f"Retorno {m['bot']['retorno_total']:.1%} > {g['min_total_return']:.0%}":
            m["bot"]["retorno_total"] > g["min_total_return"],
        f"Retorno últimos {days} días {recent_ret:.1%} > {g.get('min_recent_return', 0.0):.0%}":
            recent_ret > g.get("min_recent_return", 0.0),
    }
    if "short" in aucs:  # informativo: no bloquea, solo decide si se usan cortos
        checks[f"(cortos) AUC {aucs['short']:.3f} — {'habilitados' if 'short' in sides else 'desactivados'}"] = True
    if cfg.get("market") == "futures":
        liqs = m["salidas"].get("liquidacion", 0)
        checks[f"Liquidaciones en el backtest: {liqs} (debe ser 0)"] = liqs == 0
    passed = all(checks.values())
    # el porqué en palabras, para el escáner y el panel
    sh, dd, ret = m["bot"]["sharpe"], m["bot"]["max_drawdown"], m["bot"]["retorno_total"]
    why = [
        (auc >= g["min_auc"], f"el modelo casi no distingue buenas entradas (AUC {auc:.3f}, mín. {g['min_auc']})"),
        (sh >= g["min_sharpe"], f"ganancia poco estable para el riesgo (Sharpe {sh:.2f}, mín. {g['min_sharpe']})"),
        (m["operaciones"] >= g["min_trades"],
         f"muy pocas operaciones para confiar ({m['operaciones']}, mín. {g['min_trades']})"),
        (dd >= g["max_drawdown"], f"caída máxima muy grande ({dd:.0%}, límite {g['max_drawdown']:.0%})"),
        (ret > g["min_total_return"], f"pierde dinero en el backtest ({ret:+.0%})"),
        (recent_ret > g.get("min_recent_return", 0.0), f"pierde en los últimos {days} días ({recent_ret:+.1%})"),
    ]
    if cfg.get("market") == "futures":
        why.append((m["salidas"].get("liquidacion", 0) == 0,
                    f"{m['salidas'].get('liquidacion', 0)} liquidaciones en el backtest"))
    reasons = [txt for ok, txt in why if not ok]
    log.info("Backtest fuera de muestra %s (%s, %gx%s):\n%s", cfg["symbol"], cfg.get("market", "spot"),
             leverage(cfg), _mode_text(cfg), format_report(m))
    log.info("Filtro de calidad: %s\n%s", "APROBADO" if passed else "NO APROBADO",
             "\n".join(f"  {'✔' if ok else '✘'} {k}" for k, ok in checks.items()))
    gate = {"passed": passed, "checks": checks, "reasons": reasons, "auc": auc, "aucs": aucs, "sides": sides,
            "recent_return": recent_ret,
            "metrics": m, "evaluated_at": pd.Timestamp.now(tz="UTC").isoformat()}
    try:  # la explicación nunca debe tumbar la evaluación
        from .explain import as_text, explain
        gate["explicacion"] = explain(gate, res, cfg, df)
        log.info("En palabras:\n%s", as_text(gate["explicacion"]))
    except Exception as e:  # noqa: BLE001
        log.warning("No se pudo escribir la explicación: %s", e)
    res["oos"], res["aucs"] = oos, aucs
    return (gate, res) if return_result else gate


def learn(cfg: dict) -> dict:
    """Actualiza datos, evalúa y entrena el modelo final. Devuelve el bundle guardado."""
    df = download(cfg)
    span = (df.index[-1] - df.index[0]).days if len(df) else 0
    if span < cfg["auto"]["min_history_days"]:
        raise SystemExit(f"{cfg['symbol']} solo tiene {span} días de historia "
                         f"(mínimo {cfg['auto']['min_history_days']}).")
    from .config import tf_minutes
    from .features import volatility_cfg
    v = volatility_cfg(cfg)
    need = 200 + (v["window"] if v["garch_features"] or v["garch_stops"] else 0) + 300   # indicadores + aprender
    have = int(span * 1440 / tf_minutes(cfg["timeframe"]))
    if have < need:
        raise SystemExit(f"{cfg['symbol']}: con velas de {cfg['timeframe']} hay {have} velas de historia y el "
                         f"modelo necesita ~{need} (indicadores{' + GARCH' if need > 500 else ''} + aprender). "
                         "Usa velas más pequeñas o una moneda con más historia.")
    return fit_and_save(df, cfg)


def fit_and_save(df: pd.DataFrame, cfg: dict) -> dict:
    gate = evaluate(df, cfg)
    bundle = train_final(df, cfg)
    bundle["gate"] = gate
    joblib.dump(bundle, cfg["paths"]["model_path"])
    return bundle
