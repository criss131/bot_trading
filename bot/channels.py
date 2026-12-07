"""Estrategia de "multicanales" (método del video), automatizada.

1. Temporalidad ALTA (p. ej. 15m): se busca la línea que une los máximos más respetados
   (la de más toques, sin cierres por encima). Si el precio CIERRA por encima → rompimiento alcista.
   Lo mismo al revés con los mínimos → rompimiento bajista.
2. Temporalidad BAJA (p. ej. 5m), después del rompimiento: canal con los dos primeros mínimos
   crecientes (línea de abajo) y una paralela por el máximo entre ellos (línea de arriba).
   En un rompimiento bajista, el espejo: dos máximos decrecientes y paralela por el mínimo.
3. Dentro del canal ("la V / la U"): si el precio toca la línea de abajo y cierra dentro → LARGO,
   con stop un poco por debajo de la línea y take en la línea de arriba. Si toca la de arriba y
   cierra dentro → CORTO, al revés. Así sucesivamente mientras el canal se respete.
4. Si el canal se rompe (cierre fuera), se busca un canal en sentido contrario ("lo mismo pero al revés").

Sin mirar el futuro: un máximo/mínimo solo cuenta cuando ya pasaron `pivot_k` velas después de él.
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd

from .features import atr


@dataclass
class ChannelParams:
    ctx_factor: int = 3          # temporalidad alta = factor × baja (5m → 15m)
    pivot_k: int = 3             # una vela es máximo/mínimo si es el extremo de ±k velas
    ctx_lookback: int = 96       # velas de temporalidad alta donde se buscan los máximos/mínimos respetados
    max_pivots: int = 8          # cuántos pivotes recientes se combinan para buscar la línea
    min_touches: int = 3         # toques mínimos para que la línea cuente
    tol_atr: float = 0.3         # distancia máxima de un "toque" a la línea, en ATR
    break_atr: float = 0.1       # el cierre debe pasar la línea por esto para ser rompimiento
    stop_atr: float = 0.5        # el stop va esta distancia más allá de la línea del canal
    min_width_atr: float = 1.5   # ancho mínimo del canal para que valga la pena operarlo
    max_channel_bars: int = 288  # un canal deja de usarse tras estas velas de temporalidad baja
    min_rr: float = 1.0          # ganancia esperada / pérdida esperada mínima para entrar


def _pivots(high: np.ndarray, low: np.ndarray, k: int) -> tuple[np.ndarray, np.ndarray]:
    n = len(high)
    ph = np.zeros(n, bool)
    pl = np.zeros(n, bool)
    for i in range(k, n - k):
        win_h = high[i - k:i + k + 1]
        win_l = low[i - k:i + k + 1]
        ph[i] = high[i] == win_h.max() and np.argmax(win_h) == k
        pl[i] = low[i] == win_l.min() and np.argmin(win_l) == k
    return ph, pl


def _best_line(piv_idx: list[int], piv_val: np.ndarray, close: np.ndarray, a_tr: np.ndarray,
               t: int, p: ChannelParams, side: int):
    """Mejor línea de resistencia descendente (side=+1) o soporte ascendente (side=-1) hasta la vela t-1.

    Devuelve (a, slope, value_a, toques) o None. "Respetada" = ningún cierre la cruzó entre a y t-1.
    """
    best = None
    idx = piv_idx[-p.max_pivots:]
    for i in range(len(idx)):
        for j in range(i + 1, len(idx)):
            a, b = idx[i], idx[j]
            va, vb = piv_val[a], piv_val[b]
            if side == 1 and not vb < va:      # resistencia: máximos cada vez más bajos
                continue
            if side == -1 and not vb > va:     # soporte: mínimos cada vez más altos
                continue
            slope = (vb - va) / (b - a)
            xs = np.arange(a, t)
            line = va + slope * (xs - a)
            tol = p.tol_atr * a_tr[a:t]
            if side == 1 and np.any(close[a:t] > line + tol):
                continue
            if side == -1 and np.any(close[a:t] < line - tol):
                continue
            touches = sum(1 for q in idx[i:] if abs(piv_val[q] - (va + slope * (q - a))) <= p.tol_atr * a_tr[q])
            if touches >= p.min_touches and (best is None or touches > best[3] or
                                             (touches == best[3] and b > best[4])):
                best = (a, slope, va, touches, b)
    return best


def context_events(ctx: pd.DataFrame, p: ChannelParams) -> list[tuple[pd.Timestamp, int]]:
    """Rompimientos en temporalidad alta: [(hora de cierre de la vela, +1 alcista / -1 bajista)]."""
    h, l, c = ctx["high"].to_numpy(), ctx["low"].to_numpy(), ctx["close"].to_numpy()
    a_tr = atr(ctx).bfill().to_numpy()
    ph, pl = _pivots(h, l, p.pivot_k)
    events = []
    used_until = {1: -1, -1: -1}
    for t in range(p.pivot_k * 2 + 2, len(ctx)):
        conf = t - p.pivot_k                       # pivotes confirmados hasta aquí
        lo = max(0, t - p.ctx_lookback)
        for side, piv, vals in ((1, ph, h), (-1, pl, l)):
            cand = [i for i in range(max(lo, used_until[side] + 1), conf) if piv[i]]
            if len(cand) < 2:
                continue
            line = _best_line(cand, vals, c, a_tr, t, p, side)
            if line is None:
                continue
            a, slope, va, _, _ = line
            lv = va + slope * (t - a)
            if (side == 1 and c[t] > lv + p.break_atr * a_tr[t]) or \
               (side == -1 and c[t] < lv - p.break_atr * a_tr[t]):
                events.append((ctx.index[t], side))
                used_until[side] = t               # esa línea ya se rompió: no se vuelve a usar
    return events


def channel_signals(df: pd.DataFrame, cfg: dict, p: ChannelParams | None = None) -> dict:
    """Señales y niveles de stop/take en temporalidad baja, listos para run_backtest."""
    p = p or ChannelParams()
    step = pd.Series(df.index).diff().median()
    rule = step * p.ctx_factor
    how = {"open": "first", "high": "max", "low": "min", "close": "last", "volume": "sum"}
    ctx = df.resample(rule, label="left", closed="left").agg(
        {k: v for k, v in how.items() if k in df.columns}).dropna()
    # el evento de contexto se conoce cuando cierra su vela alta = última vela baja de ese bloque
    ev = {}
    for ts, side in context_events(ctx, p):
        avail = ts + rule - step
        ev[avail] = side

    h, l, c = df["high"].to_numpy(), df["low"].to_numpy(), df["close"].to_numpy()
    a_tr = atr(df).bfill().to_numpy()
    ph, pl = _pivots(h, l, p.pivot_k)
    n = len(df)
    sig_l, sig_s = np.zeros(n), np.zeros(n)
    stop_l, take_l = np.full(n, np.nan), np.full(n, np.nan)
    stop_s, take_s = np.full(n, np.nan), np.full(n, np.nan)
    allow_short = cfg.get("market") == "futures" and cfg.get("futures", {}).get("allow_short", True)

    building = None        # (dir, desde)
    chan = None            # dict(dir, a, slope, va, offset, start)
    n_channels = 0
    for t in range(n):
        ts = df.index[t]
        if ts in ev:
            building, chan = (ev[ts], t), None

        if building is not None and chan is None:
            d, since = building
            conf = t - p.pivot_k
            piv, vals = (pl, l) if d == 1 else (ph, h)
            pts = [i for i in range(since, conf + 1) if piv[i]]
            # primer pivote = el más extremo hasta ahora; segundo = posterior y más alto (d=1) / bajo (d=-1)
            for j in range(1, len(pts)):
                first = min(pts[:j], key=lambda q: vals[q]) if d == 1 else max(pts[:j], key=lambda q: vals[q])
                second = pts[j]
                if (d == 1 and vals[second] > vals[first]) or (d == -1 and vals[second] < vals[first]):
                    slope = (vals[second] - vals[first]) / (second - first)
                    xs = np.arange(first, t + 1)
                    base = vals[first] + slope * (xs - first)
                    offset = (h[first:t + 1] - base).max() if d == 1 else (base - l[first:t + 1]).max()
                    if offset >= p.min_width_atr * a_tr[t]:
                        chan = dict(dir=d, a=first, slope=slope, va=vals[first], offset=offset, start=t)
                        n_channels += 1
                    break

        if chan is None:
            continue
        base = chan["va"] + chan["slope"] * (t - chan["a"])
        lower, upper = (base, base + chan["offset"]) if chan["dir"] == 1 else (base - chan["offset"], base)
        tol, brk = p.tol_atr * a_tr[t], p.break_atr * a_tr[t]

        if c[t] < lower - brk or c[t] > upper + brk:        # el canal se rompió → canal contrario
            building, chan = ((-1 if c[t] < lower - brk else 1), t), None
            continue
        if t - chan["start"] > p.max_channel_bars:
            building, chan = None, None
            continue

        if l[t] <= lower + tol and c[t] > lower:            # toca abajo y cierra dentro → largo
            st, tk = lower - p.stop_atr * a_tr[t], upper - tol
            if (tk - c[t]) >= p.min_rr * (c[t] - st) > 0:
                sig_l[t], stop_l[t], take_l[t] = 0.99, st, tk
        if allow_short and h[t] >= upper - tol and c[t] < upper:   # toca arriba y cierra dentro → corto
            st, tk = upper + p.stop_atr * a_tr[t], lower + tol
            if (c[t] - tk) >= p.min_rr * (st - c[t]) > 0:
                sig_s[t], stop_s[t], take_s[t] = 0.99, st, tk

    idx = df.index
    probs = {"long": pd.Series(sig_l, index=idx)}
    if allow_short:
        probs["short"] = pd.Series(sig_s, index=idx)
    levels = {"long_stop": pd.Series(stop_l, index=idx), "long_take": pd.Series(take_l, index=idx),
              "short_stop": pd.Series(stop_s, index=idx), "short_take": pd.Series(take_s, index=idx)}
    return {"probs": probs, "levels": levels, "n_context_breaks": len(ev), "n_channels": n_channels,
            "n_long_signals": int((sig_l > 0).sum()), "n_short_signals": int((sig_s > 0).sum())}


def backtest_channels(df: pd.DataFrame, cfg: dict, p: ChannelParams | None = None,
                      starting_quote: float | None = None) -> dict:
    import copy

    from .backtest import run_backtest
    p = p or ChannelParams()
    out = channel_signals(df, cfg, p)
    c = copy.deepcopy(cfg)
    c["strategy"]["enter_threshold"] = 0.5
    c["strategy"]["exit_threshold"] = 0.0
    c["strategy"]["max_hold_bars"] = p.max_channel_bars
    res = run_backtest(df, out["probs"], c, starting_quote=starting_quote or cfg["dry_run"]["starting_quote"],
                       kill_switch=False, levels=out["levels"])
    res["signals"] = {k: v for k, v in out.items() if k.startswith("n_")}
    return res


# Variantes declaradas ANTES de mirar resultados (para no "ajustar a la suerte").
VARIANTS = {
    "base": {},
    "estricto": {"min_touches": 4, "min_rr": 1.5},
    "amplio": {"tol_atr": 0.5, "stop_atr": 0.8, "min_width_atr": 2.5},
}
CTX_FACTOR = {"5m": 3, "15m": 4, "1h": 4, "4h": 6}   # 5m→15m, 15m→1h, 1h→4h, 4h→1d


def gate(res: dict, cfg: dict) -> dict:
    """Mismo filtro de calidad que el modelo (sin AUC: aquí no hay modelo)."""
    g = cfg["auto"]["gate"]
    m, eq = res["metrics"], res["equity"]
    days = g.get("recent_days", 90)
    recent = eq[eq.index >= eq.index[-1] - pd.Timedelta(days=days)]
    rr = float(recent.iloc[-1] / recent.iloc[0] - 1) if len(recent) > 1 else 0.0
    checks = {
        f"Sharpe {m['bot']['sharpe']:.2f} >= {g['min_sharpe']}": m["bot"]["sharpe"] >= g["min_sharpe"],
        f"Operaciones {m['operaciones']} >= {g['min_trades']}": m["operaciones"] >= g["min_trades"],
        f"Max drawdown {m['bot']['max_drawdown']:.1%} >= {g['max_drawdown']:.0%}":
            m["bot"]["max_drawdown"] >= g["max_drawdown"],
        f"Retorno {m['bot']['retorno_total']:.1%} > 0%": m["bot"]["retorno_total"] > g["min_total_return"],
        f"Retorno últimos {days} días {rr:.1%} > 0%": rr > g.get("min_recent_return", 0.0),
        f"Liquidaciones {m['salidas'].get('liquidacion', 0)} = 0": m["salidas"].get("liquidacion", 0) == 0,
    }
    return {"passed": all(checks.values()), "checks": checks, "recent_return": rr}


def report(df: pd.DataFrame, cfg: dict, ctx_factor: int) -> list[dict]:
    """Prueba las variantes con costos normales y con costos dobles. Imprime una tabla."""
    import copy
    rows = []
    for name, kw in VARIANTS.items():
        p = ChannelParams(ctx_factor=ctx_factor, **kw)
        for cx in (1, 2):
            c = copy.deepcopy(cfg)
            c["futures"]["fee"] *= cx
            c["costs"]["fee"] *= cx
            c["costs"]["slippage"] *= cx
            res = backtest_channels(df, c, p)
            gt = gate(res, c)
            m = res["metrics"]
            rows.append({"variante": name, "costos": f"x{cx}", "retorno": m["bot"]["retorno_total"],
                         "sharpe": m["bot"]["sharpe"], "drawdown": m["bot"]["max_drawdown"],
                         "ops": m["operaciones"], "win": m["win_rate"], "ult_90d": gt["recent_return"],
                         "aprobado": gt["passed"],
                         "lados": {k: round(v["pnl"], 2) for k, v in m["por_lado"].items()}})
    print(f"\n{'variante':10s} {'costos':6s} {'retorno':>8s} {'sharpe':>6s} {'drawdown':>8s} {'ops':>4s} "
          f"{'win':>4s} {'últ.90d':>8s}  resultado")
    for r in rows:
        print(f"{r['variante']:10s} {r['costos']:6s} {r['retorno']:>+8.1%} {r['sharpe']:>6.2f} "
              f"{r['drawdown']:>8.1%} {r['ops']:>4d} {r['win']:>4.0%} {r['ult_90d']:>+8.1%}  "
              f"{'APROBADO' if r['aprobado'] else 'no aprueba'}  PnL por lado (USDT): {r['lados']}")
    ok = [r for r in rows if r["aprobado"] and r["costos"] == "x2"]
    print("\nConclusión: " + (
        "la variante " + ", ".join(r["variante"] for r in ok) + " aprueba incluso con costos dobles."
        if ok else "ninguna variante aprueba con costos dobles: con estos datos el método no da ventaja "
                   "suficiente para operarlo con dinero real."))
    return rows
