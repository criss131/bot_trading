"""Backtest vela a vela con comisiones, slippage, funding, liquidación y las mismas reglas que en vivo.

Contabilidad única para spot y futuros:
  equity = caja + side * qty * (precio - entrada)
Al abrir solo se descuenta la comisión; al cerrar se suma la ganancia/pérdida.
En spot el apalancamiento es 1 (la posición nunca supera el capital).
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from .config import fee as fee_for
from .config import leverage as leverage_for
from .features import atr
from .risk import RiskManager, liquidation_price, liquidation_safe
from .strategy import LONG, SHORT, Position, barrier_hit, barriers, decide


def _as_probs(proba) -> dict:
    if isinstance(proba, dict):
        return {k: v for k, v in proba.items() if v is not None}
    return {"long": proba}


def run_backtest(df: pd.DataFrame, proba, cfg: dict, starting_quote: float = 1000.0,
                 kill_switch: bool = True, atr_series: pd.Series | None = None,
                 levels: dict | None = None) -> dict:
    """kill_switch=False: para EVALUAR el modelo en todo el periodo. Con el kill switch, la primera
    racha mala detiene el backtest y el resto de los años queda sin evaluar."""
    futures = cfg.get("market") == "futures"
    fee, slip = fee_for(cfg), cfg["costs"]["slippage"]
    lev = leverage_for(cfg)
    fut = cfg.get("futures", {})
    mmr = fut.get("maintenance_margin", 0.005)
    buffer = fut.get("liq_buffer", 2.0)
    step_h = pd.Series(df.index).diff().median() / pd.Timedelta(hours=1)
    funding_per_bar = fut.get("funding_rate_8h", 0.0) * step_h / 8 if futures else 0.0
    risk = RiskManager.from_config(cfg)
    a = atr(df) if atr_series is None else atr_series.reindex(df.index).ffill()

    probs = {k: v.reindex(df.index) for k, v in _as_probs(proba).items()}
    first = min((p.first_valid_index() for p in probs.values() if p.first_valid_index() is not None),
                default=None)
    if first is None:
        raise ValueError("No hay probabilidades para hacer backtest.")
    df = df.loc[first:]

    cash, pos = starting_quote, Position()
    peak = day_start = cash
    current_day = None
    halted = False
    skipped_liq = 0
    equity_curve, trades = [], []

    def close(price: float, ts, reason: str):
        nonlocal cash, pos
        px = price * (1 - pos.side * slip)
        pnl = pos.upnl(px) - pos.qty * px * fee
        if futures and reason == "stop" and (px - pos.liq) * pos.side <= 0:
            pnl = -pos.qty * pos.entry / pos.leverage - pos.qty * px * fee  # liquidado: pierde el margen
            reason = "liquidacion"
        cash += pnl
        open_fee = pos.qty * pos.entry * fee
        trades.append({"salida": ts, "lado": pos.name, "entrada": pos.entry, "precio_salida": px,
                       "qty": pos.qty, "pnl": pnl - open_fee,
                       "ret": (pnl - open_fee) / (pos.qty * pos.entry / pos.leverage),
                       "motivo": reason, "velas": pos.bars_held})
        pos = Position()

    for ts, o, h, l, c in zip(df.index, df["open"], df["high"], df["low"], df["close"]):
        # 1) stop / take dentro de la vela (posición abierta en un cierre anterior)
        hit = barrier_hit(pos, l, h)
        if hit == "stop":  # con gap en la apertura, sale al precio de apertura (peor)
            close(min(o, pos.stop) if pos.side == LONG else max(o, pos.stop), ts, "stop")
        elif hit == "take":
            close(max(o, pos.take) if pos.side == LONG else min(o, pos.take), ts, "take")

        if pos.open and funding_per_bar:
            cash -= pos.qty * c * funding_per_bar   # conservador: se cobra a largos y cortos

        equity = cash + pos.upnl(c)
        if ts.date() != current_day:
            current_day, day_start = ts.date(), equity
        peak = max(peak, equity)

        if kill_switch and risk.drawdown_breached(equity, peak) and not halted:
            if pos.open:
                close(c, ts, "kill_switch")
            halted = True
            equity = cash

        p = {k: v.get(ts, np.nan) for k, v in probs.items()}
        p = {k: (float(v) if np.isfinite(v) else None) for k, v in p.items()}
        if any(v is not None for v in p.values()) and not halted:
            if pos.open:
                pos.bars_held += 1
            action = decide(p, pos, cfg)
            if action == "exit":
                own = p.get("long" if pos.side == LONG else "short")
                close(c, ts, "señal" if own is not None and own < cfg["strategy"]["exit_threshold"] else "tiempo")
            elif action in ("enter_long", "enter_short"):
                side = LONG if action == "enter_long" else SHORT
                ok, _ = risk.can_open(equity, day_start, peak if kill_switch else 0.0)
                px = c * (1 + side * slip)
                stop, take = barriers(px, a.loc[ts], cfg, side)
                if levels is not None:   # estrategias con stop/take propios (p. ej. canales)
                    k = "long" if side == LONG else "short"
                    ls, lt = levels[f"{k}_stop"].get(ts, np.nan), levels[f"{k}_take"].get(ts, np.nan)
                    if np.isfinite(ls) and np.isfinite(lt):
                        stop, take = float(ls), float(lt)
                    if (take - px) * side <= 0 or (px - stop) * side <= 0:
                        ok = False
                liq = liquidation_price(px, side, lev, mmr) if futures else 0.0
                if ok and futures and not liquidation_safe(px, stop, liq, buffer):
                    skipped_liq += 1
                    ok = False
                qty = risk.position_size(equity, px, stop, lev) if ok else 0.0
                if not futures:
                    qty = min(qty, cash / (px * (1 + fee)))
                if qty > 0:
                    cash -= qty * px * fee
                    pos = Position(qty=qty, entry=px, stop=stop, take=take, side=side,
                                   leverage=lev, liq=liq)

        equity_curve.append((ts, cash + pos.upnl(c)))

    if pos.open:
        close(df["close"].iloc[-1], df.index[-1], "fin")
        equity_curve[-1] = (df.index[-1], cash)

    eq = pd.Series(dict(equity_curve), name="equity")
    tr = pd.DataFrame(trades)
    bh = df["close"] / df["close"].iloc[0] * starting_quote
    m = metrics(eq, tr, bh, halted)
    m["saltadas_por_liquidacion"] = skipped_liq
    m["apalancamiento"] = lev
    return {"equity": eq, "trades": tr, "buy_hold": bh, "metrics": m}


def _bars_per_year(index: pd.DatetimeIndex) -> float:
    step = pd.Series(index).diff().median()
    return pd.Timedelta(days=365) / step


def _stats(eq: pd.Series) -> dict:
    rets = eq.pct_change().dropna()
    bpy = _bars_per_year(eq.index)
    years = (eq.index[-1] - eq.index[0]) / pd.Timedelta(days=365)
    total = eq.iloc[-1] / eq.iloc[0] - 1
    sharpe = rets.mean() / rets.std() * np.sqrt(bpy) if rets.std() > 0 else 0.0
    dd = (eq / eq.cummax() - 1).min()
    cagr = (1 + total) ** (1 / years) - 1 if years > 0 and total > -1 else float("nan")
    return {"retorno_total": total, "cagr": cagr, "sharpe": sharpe, "max_drawdown": dd}


def metrics(eq: pd.Series, trades: pd.DataFrame, bh: pd.Series, halted: bool) -> dict:
    m = {"bot": _stats(eq), "buy_hold": _stats(bh)}
    n = len(trades)
    m["operaciones"] = n
    m["win_rate"] = float((trades["pnl"] > 0).mean()) if n else 0.0
    m["ret_medio_op"] = float(trades["ret"].mean()) if n else 0.0
    m["salidas"] = trades["motivo"].value_counts().to_dict() if n else {}
    m["por_lado"] = ({lado: {"ops": int(len(g)), "pnl": float(g["pnl"].sum()),
                             "win_rate": float((g["pnl"] > 0).mean())}
                      for lado, g in trades.groupby("lado")} if n else {})
    m["kill_switch_activado"] = halted
    return m


def format_report(m: dict) -> str:
    b, h = m["bot"], m["buy_hold"]
    lines = [
        "                    BOT        BUY&HOLD",
        f"Retorno total   {b['retorno_total']:>9.1%}   {h['retorno_total']:>9.1%}",
        f"CAGR            {b['cagr']:>9.1%}   {h['cagr']:>9.1%}",
        f"Sharpe          {b['sharpe']:>9.2f}   {h['sharpe']:>9.2f}",
        f"Max drawdown    {b['max_drawdown']:>9.1%}   {h['max_drawdown']:>9.1%}",
        "",
        f"Operaciones: {m['operaciones']} | win rate: {m['win_rate']:.1%} | "
        f"retorno medio/op (sobre margen): {m['ret_medio_op']:.2%}",
        f"Salidas: {m['salidas']}",
    ]
    if m.get("apalancamiento", 1) > 1:
        lines.append(f"Apalancamiento: {m['apalancamiento']:g}x | operaciones descartadas por "
                     f"liquidación cercana: {m.get('saltadas_por_liquidacion', 0)}")
    for lado, d in m.get("por_lado", {}).items():
        lines.append(f"  {lado}: {d['ops']} ops | PnL {d['pnl']:.2f} | win rate {d['win_rate']:.1%}")
    if m["kill_switch_activado"]:
        lines.append("⚠ El kill switch de drawdown se activó durante el backtest.")
    return "\n".join(lines)
