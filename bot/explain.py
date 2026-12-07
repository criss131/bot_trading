"""Explica un backtest en palabras: veredicto, por qué salió así y qué hacer.

Son reglas fijas sobre los números del backtest (no es una IA ni una predicción): lo mismo que se le
explicaría a alguien mirando el reporte. Se usa en la consola del bot, en el panel y en el escáner.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from .config import decision_label, decision_seconds, hourly, leverage, roll_n


def _pct(x: float, signed: bool = True) -> str:
    return f"{x * 100:+.1f}%" if signed else f"{x * 100:.1f}%"


def _n(k: int, word: str) -> str:
    return f"{k} {word}" + ("" if k == 1 else "s")


def _vol_pct(df: pd.DataFrame | None, cfg: dict) -> float | None:
    """Cuánto se mueve en promedio una vela de la estrategia (ATR en % del precio), mediana del periodo."""
    if df is None or len(df) < 50:
        return None
    from .features import atr, rolling_bars
    try:
        bars = rolling_bars(df, roll_n(cfg), roll_n(cfg) - 1) if hourly(cfg) else df
        a = (atr(bars) / bars["close"]).dropna()
        return float(a.median()) if len(a) else None
    except Exception:  # noqa: BLE001
        return None


def explain(gate: dict, res: dict, cfg: dict, df: pd.DataFrame | None = None) -> dict:
    m = res["metrics"]
    b, h = m["bot"], m["buy_hold"]
    g = cfg["auto"]["gate"]
    eq = res["equity"]
    days = max(1, (eq.index[-1] - eq.index[0]).days) if len(eq) > 1 else 0
    n = m["operaciones"]
    wr = m["win_rate"]
    sal = m.get("salidas", {})
    lados = m.get("por_lado", {})
    rr_days = g.get("recent_days", 90)
    recent = gate.get("recent_return", m.get("retorno_reciente", 0.0))
    sm, tm = cfg["strategy"]["atr_stop_mult"], cfg["strategy"]["atr_take_mult"]
    be = sm / (sm + tm)                                      # aciertos para empatar sin comisiones
    ret, bh = b["retorno_total"], h["retorno_total"]
    causes: list[str] = []

    # --- resumen
    combo = (f"velas de {cfg['timeframe']}, {decision_label(decision_seconds(cfg))}"
             + (f", {leverage(cfg):g}x" if cfg.get("market") == "futures" else ""))
    summary = (f"En {days} días probados ({combo}) el bot {'ganó' if ret > 0 else 'perdió'} "
               f"{_pct(abs(ret), False)} ({_pct(b['cagr'])} al año); comprar y mantener "
               f"{'subió' if bh > 0 else 'bajó'} {_pct(abs(bh), False)}. Su peor caída fue {_pct(b['max_drawdown'])}"
               f" y hizo {n} operaciones (ganó el {wr * 100:.0f}%).")

    # --- tendencia contra los lados
    n_short = lados.get("CORTO", {}).get("ops", 0)
    n_long = lados.get("LARGO", {}).get("ops", 0)
    if n and bh > 0.3 and n_short / n > 0.6 and ret <= 0:
        causes.append(f"Apostó en contra de la tendencia: la moneda subió {_pct(bh, False)} y {n_short} de sus {n} "
                      "operaciones fueron cortos.")
    elif n and bh < -0.3 and n_long / n > 0.6 and ret <= 0:
        causes.append(f"Apostó en contra de la tendencia: la moneda bajó {_pct(abs(bh), False)} y {n_long} de sus "
                      f"{n} operaciones fueron largos.")
    # --- resultado por lado
    side_txt = []
    for lado, nom in (("LARGO", "largos"), ("CORTO", "cortos")):
        d = lados.get(lado)
        if d and d["ops"]:
            side_txt.append((nom, d))
    if len(side_txt) == 2 and (side_txt[0][1]["pnl"] > 0) != (side_txt[1][1]["pnl"] > 0):
        win = next(x for x in side_txt if x[1]["pnl"] > 0)
        lose = next(x for x in side_txt if x[1]["pnl"] <= 0)
        causes.append(f"Solo ganaron los {win[0]} ({win[1]['pnl']:+.2f} USDT); los {lose[0]} perdieron "
                      f"{lose[1]['pnl']:+.2f} USDT en {lose[1]['ops']} operaciones.")
    elif ret <= 0 and len(side_txt) == 2 and all(d["pnl"] <= 0 for _, d in side_txt):
        causes.append("Perdió tanto en largos como en cortos: " + ", ".join(
            f"{nom} {d['pnl']:+.2f} USDT" for nom, d in side_txt) + ".")
    elif ret <= 0 and len(side_txt) == 1 and side_txt[0][1]["pnl"] <= 0:
        nom, d = side_txt[0]
        causes.append(f"Todas sus operaciones fueron {nom} y en conjunto perdieron {d['pnl']:+.2f} USDT.")
    aucs = gate.get("aucs", {})
    if "short" in aucs and "short" not in gate.get("sides", []):
        causes.append(f"Los cortos quedaron desactivados: ese modelo no tiene señal (AUC {aucs['short']:.3f}), "
                      "así que solo puede ganar cuando la moneda sube.")
    # --- aciertos frente a lo necesario
    if n:
        need = be * 100 + 2                                   # +2 puntos aprox. por comisiones y deslizamiento
        stops, takes = sal.get("stop", 0), sal.get("take", 0)
        if wr * 100 < need:
            causes.append(f"Ganó solo el {wr * 100:.0f}% de las operaciones y necesita ~{need:.0f}% para no perder "
                          f"(el take está a {tm / sm:.1f} veces la distancia del stop): le saltaron {_n(stops, 'stop')} "
                          f"contra {_n(takes, 'take')}.")
        elif ret > 0:
            causes.append(f"Ganó el {wr * 100:.0f}% de las operaciones, por encima del ~{need:.0f}% que necesita "
                          f"({_n(takes, 'take')} contra {_n(stops, 'stop')}).")
        t_share = sal.get("tiempo", 0) / n
        if t_share > 0.3:
            causes.append(f"El {t_share * 100:.0f}% de las operaciones se cerró por tiempo: el precio no llegó ni al "
                          "take ni al stop. Entra sin una dirección clara o la moneda se mueve poco para esos niveles.")
    # --- calidad del modelo
    auc = gate.get("auc", np.nan)
    if np.isfinite(auc):
        if auc < g["min_auc"]:
            causes.append(f"El modelo casi no distingue buenas entradas (AUC {auc:.3f}; 0.50 es lanzar una moneda).")
        elif ret <= 0:
            causes.append(f"El modelo distingue algo (AUC {auc:.3f}), pero no lo suficiente para superar comisiones "
                          "y stops.")
    # --- historia y cantidad de operaciones
    if days < 365:
        causes.append(f"Tiene poca historia: solo {days} días fuera de muestra. Menos de un año no alcanza para que "
                      "el modelo aprenda patrones fiables.")
    if n < 80:
        causes.append(f"Solo {n} operaciones: con tan pocas, el resultado (bueno o malo) puede ser casualidad.")
    # --- momento actual
    if ret > 0 and recent <= 0:
        causes.append(f"Funcionó antes, pero en los últimos {rr_days} días viene perdiendo ({_pct(recent)}): el mercado "
                      "cambió y el filtro prefiere esperar.")
    elif ret <= 0 and recent > 0:
        causes.append(f"Mejoró en los últimos {rr_days} días ({_pct(recent)}), pero en el conjunto pierde.")
    if b["max_drawdown"] < g["max_drawdown"]:
        causes.append(f"Su peor caída ({_pct(b['max_drawdown'])}) es mayor que la que tolera el filtro "
                      f"({_pct(g['max_drawdown'])}).")
    vol = _vol_pct(df, cfg)
    if vol is not None and vol > 0.04:
        causes.append(f"Es muy volátil (se mueve ~{vol * 100:.1f}% por vela de {cfg['timeframe']}): el precio puede "
                      "saltar el stop antes de que se ejecute la orden.")
    liqs = sal.get("liquidacion", 0)
    if liqs:
        causes.append(f"Se liquidó {liqs} {'vez' if liqs == 1 else 'veces'} en el backtest: con {leverage(cfg):g}x el stop quedó más lejos "
                      "que la liquidación. Baja el apalancamiento.")
    skipped = m.get("saltadas_por_liquidacion", 0)
    if cfg.get("market") == "futures" and n and skipped >= max(3, 0.1 * n):
        causes.append(f"Se descartaron {skipped} entradas porque la liquidación quedaba cerca del stop: con "
                      f"{leverage(cfg):g}x opera menos. Bajar el apalancamiento le daría más entradas.")
    if gate["passed"] and b["sharpe"] > 2.5 and n < 150:
        causes.append("Los números son muy buenos para tan pocas operaciones: tómalos como optimistas.")
    if gate["passed"] and bh > ret > 0:
        causes.append(f"Comprar y mantener habría ganado más ({_pct(bh)}), pero con caídas de hasta "
                      f"{_pct(h['max_drawdown'])}: el bot gana menos y arriesga mucho menos.")

    # --- qué hacer
    if gate["passed"]:
        todo = ("Puedes operarla con esta combinación. Empieza en dry-run o con poco capital y, en unas semanas, "
                "compara lo real con este backtest.")
    elif days < 365 or n < 80:
        todo = "Descártala por ahora y vuelve a probarla cuando tenga más historia."
    elif cfg["timeframe"] != "4h" or (decision_seconds(cfg) and decision_seconds(cfg) < 3600):
        todo = ("Prueba con velas de 4h y decide cada 1h, la combinación que mejor ha funcionado. Si tampoco "
                "aprueba, descártala por ahora.")
    else:
        todo = ("Descártala por ahora o prueba otra combinación en el Backtest. Un bot con esta moneda queda en "
                "observación y se vuelve a evaluar solo cada semana.")
    verdict = ("Aprobado: el bot puede operar esta combinación." if gate["passed"]
               else "No aprobado: el bot no la operaría (queda en observación).")
    return {"veredicto": verdict, "resumen": summary, "causas": causes, "que_hacer": todo}


def as_text(e: dict) -> str:
    """Para la consola."""
    lines = [e["veredicto"], "", e["resumen"]]
    if e["causas"]:
        lines += ["", "Por qué:"] + [f"  - {c}" for c in e["causas"]]
    lines += ["", "Qué hacer: " + e["que_hacer"]]
    return "\n".join(lines)


def as_markdown(e: dict) -> str:
    """Para el panel."""
    md = [f"**{e['veredicto']}**", "", e["resumen"]]
    if e["causas"]:
        md += ["", "**Por qué**"] + [f"- {c}" for c in e["causas"]]
    md += ["", f"**Qué hacer:** {e['que_hacer']}"]
    return "\n".join(md)
