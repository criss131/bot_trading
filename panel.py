"""Panel de control del bot. Ejecutar con:  streamlit run panel.py  (o iniciar_panel.bat)"""
from __future__ import annotations

import copy
from pathlib import Path

import pandas as pd
import streamlit as st

from bot import panel_utils as pu

st.set_page_config(page_title="Bot de trading", page_icon=":material/candlestick_chart:", layout="wide")

# --------------------------------------------------------------------------- campos editables
# (ruta en config.yaml, etiqueta, tipo, opciones, ayuda)
PCT = "pct"
SECTIONS = [
    ("General", [
        (("exchange",), "Exchange", "select", {"options": ["binance", "bybit", "okx", "kucoin", "kraken"]},
         "Exchange donde opera (vía ccxt)."),
        (("api_domain",), "Dominio de la API de Binance", "select", {"options": ["binance.com", "binance.bh"]},
         "binance.com para la mayoría de cuentas. Si tu cuenta es de Binance Bahrain (entras por binance.bh) "
         "y 'Probar conexión' falla, prueba binance.bh."),
        (("symbol",), "Moneda por defecto", "text", {},
         "Se usa cuando no eliges moneda al iniciar. Formato MONEDA/USDT."),
        (("market",), "Mercado por defecto (línea de comandos)", "select", {"options": ["spot", "futures"]},
         "spot: sin apalancamiento, solo compra. futures: perpetuos con apalancamiento y cortos. "
         "Desde el panel eliges el mercado al iniciar cada bot."),
        (("timeframe",), "Velas por defecto", "select",
         {"options": ["15m", "30m", "1h", "2h", "4h", "6h", "12h", "1d"]},
         "Tamaño de cada vela con la que decide el modelo. Al iniciar cada bot puedes elegir otra. Todo lo que se "
         "mide en velas (stop, take, duración máxima) cambia de significado. 1 semana no se puede: no hay "
         "historia suficiente. Con 1d se piden ~5 años de historia (solo monedas antiguas)."),
        (("history_days",), "Días de historia para entrenar", "int", {"min": 180, "max": 3650, "step": 30},
         "Más historia = más ejemplos, pero incluye mercados más viejos."),
        (("mode",), "Modo por defecto (línea de comandos)", "select",
         {"options": ["dry-run", "testnet", "live"]},
         "Solo afecta a la línea de comandos sin --mode. Desde el panel eliges el modo al iniciar cada bot."),
    ]),
    ("Estrategia", [
        (("strategy", "enter_threshold"), "Umbral de compra (probabilidad)", "slider",
         {"min": 0.30, "max": 0.95, "step": 0.01},
         "El bot compra si el modelo estima una probabilidad de éxito mayor o igual. Más alto = menos operaciones, más selectivas."),
        (("strategy", "exit_threshold"), "Umbral de salida anticipada", "slider",
         {"min": 0.0, "max": 0.80, "step": 0.01},
         "0 = desactivada (recomendado): la operación termina en stop, take o tiempo. Si la usas, debe quedar "
         "bien por debajo de la 'tasa base' del backtest o cortará las operaciones ganadoras."),
        (("strategy", "atr_stop_mult"), "Stop-loss (× ATR)", "float", {"min": 0.5, "max": 10.0, "step": 0.25},
         "Distancia del stop-loss en múltiplos de la volatilidad (ATR)."),
        (("strategy", "atr_take_mult"), "Take-profit (× ATR)", "float", {"min": 0.5, "max": 15.0, "step": 0.25},
         "Distancia del take-profit en múltiplos del ATR."),
        (("strategy", "max_hold_bars"), "Máximo de velas en posición", "int", {"min": 1, "max": 500, "step": 1},
         "Cierra la posición si pasa este número de velas sin tocar stop ni take."),
        (("strategy", "decide_every"), "Decide cada (por defecto)", "select",
         {"options": ["cierre", "12h", "6h", "4h", "2h", "1h", "30m", "15m", "5m", "3m", "1m", "30s", "15s"]},
         "cierre = solo al cerrar cada vela. Si no, decide más seguido usando la vela que termina en ese momento "
         "(velas desfasadas). Debe dividir exacto a la vela (con 1h: 30m, 15m, 5m... sí; 2h no). El filtro de calidad "
         "se prueba como mínimo cada 5 min; por debajo de eso (1m, 30s, 15s) solo se decide así en vivo. Cada opción "
         "es un bot distinto. Al iniciar cada bot puedes elegir otra."),
        (("volatility", "garch_features"), "Usar pronóstico de volatilidad GARCH", "bool", {},
         "Le da al modelo un dato más: cuánto espera GARCH que se mueva el precio en la próxima vela. "
         "En las pruebas mejoró el Sharpe con velas de 4h (DOGE, ADA, NEAR, SUI), pero no con DOGE "
         "decidiendo cada hora. Reentrena y vuelve a pasar el filtro al reiniciar el bot."),
    ]),
    ("Riesgo", [
        (("risk", "risk_per_trade"), "Riesgo por operación", PCT, {"min": 0.1, "max": 5.0, "step": 0.1},
         "Cuánto del capital del bot pierdes si salta el stop. 1% es lo usual."),
        (("risk", "max_position_pct"), "Posición máxima", PCT, {"min": 5.0, "max": 100.0, "step": 5.0},
         "Tope del capital del bot que puede estar en una sola posición."),
        (("risk", "max_daily_loss_pct"), "Pérdida diaria máxima", PCT, {"min": 0.5, "max": 20.0, "step": 0.5},
         "Si el bot pierde esto en el día (UTC), no abre más posiciones hasta el día siguiente."),
        (("risk", "max_drawdown_pct"), "Drawdown máximo (kill switch)", PCT, {"min": 2.0, "max": 50.0, "step": 1.0},
         "Si cae esto desde su máximo, vende y se apaga. Hay que reactivarlo a mano."),
        (("risk", "min_notional"), "Orden mínima (USDT)", "float", {"min": 1.0, "max": 1000.0, "step": 1.0},
         "No envía órdenes más pequeñas que esto (Binance exige ~5 USDT)."),
        (("risk", "min_order_bump"), "Modo cuenta pequeña", "bool", {},
         "Si la orden calculada no llega al mínimo del exchange, la sube al mínimo SOLO si la pérdida "
         "al stop no pasa del límite de abajo. Necesario con capitales de ~10 USD."),
        (("risk", "max_risk_if_bumped"), "Riesgo máximo al subir al mínimo", PCT,
         {"min": 0.5, "max": 10.0, "step": 0.5},
         "Con 10 USD y 3%, una operación nunca arriesga más de 0.30 USD."),
    ]),
    ("Futuros y apalancamiento", [
        (("futures", "leverage"), "Apalancamiento por defecto", "int", {"min": 1, "max": 8, "step": 1},
         "Tope absoluto: 8x. Al iniciar cada bot puedes elegir otro. Con el dimensionamiento por riesgo NO aumenta "
         "la pérdida si salta el stop (siempre ~1% del capital), solo usa menos margen. Pero acerca la liquidación: "
         "a 8x está a ~12% del precio, y el bot descarta las entradas cuyo stop no quede a menos de la mitad de esa "
         "distancia (con stops amplios, a 8x opera mucho menos)."),
        (("futures", "allow_short"), "Permitir cortos (ganar cuando baja)", "bool", {},
         "Entrena un segundo modelo para cortos. Solo se usa si ese modelo muestra señal (AUC mínimo)."),
        (("futures", "margin_mode"), "Tipo de margen", "select", {"options": ["isolated", "cross"]},
         "isolated (recomendado): una liquidación solo pierde el margen de esa posición. "
         "cross: puede consumir todo tu saldo de futuros."),
        (("futures", "exchange_stops"), "Stop y take colocados en el exchange", "bool", {},
         "Muy recomendado: protegen la posición aunque tu PC se apague o pierda internet."),
        (("futures", "liq_buffer"), "Margen de seguridad de liquidación (×)", "float",
         {"min": 1.2, "max": 10.0, "step": 0.1},
         "La liquidación debe quedar al menos esta cantidad de veces más lejos que el stop; si no, no opera."),
        (("futures", "fee"), "Comisión de futuros", PCT, {"min": 0.0, "max": 0.5, "step": 0.005, "format": "%.3f"},
         "Binance USDT-M taker: 0.05%."),
        (("futures", "funding_rate_8h"), "Funding estimado cada 8h", PCT,
         {"min": 0.0, "max": 0.5, "step": 0.001, "format": "%.3f"},
         "Costo de mantener la posición abierta (para el backtest). Típico: 0.01%."),
        (("futures", "maintenance_margin"), "Margen de mantenimiento", PCT,
         {"min": 0.1, "max": 5.0, "step": 0.1}, "Para estimar el precio de liquidación."),
    ]),
    ("Capital y ejecución", [
        (("live", "max_capital_quote"), "Capital por defecto por bot (USDT)", "float",
         {"min": 5.0, "max": 1_000_000.0, "step": 10.0},
         "Tope que cada bot puede usar si no indicas otro al iniciarlo."),
        (("live", "poll_seconds"), "Revisar precio cada (segundos)", "int", {"min": 5, "max": 600, "step": 5},
         "Cada cuánto vigila stop/take y si cerró una vela."),
        (("live", "max_consecutive_errors"), "Errores seguidos antes de detenerse", "int",
         {"min": 1, "max": 100, "step": 1}, "Protección ante caídas de internet o del exchange."),
        (("live", "model_max_age_days"), "Avisar si el modelo tiene más de (días)", "int",
         {"min": 1, "max": 365, "step": 1}, "Solo es un aviso en el log."),
        (("dry_run", "starting_quote"), "Saldo simulado en dry-run (USDT)", "float",
         {"min": 10.0, "max": 1_000_000.0, "step": 100.0}, "También es el capital inicial del backtest."),
    ]),
    ("Costos", [
        (("costs", "fee"), "Comisión por operación", PCT, {"min": 0.0, "max": 1.0, "step": 0.005, "format": "%.3f"},
         "Binance spot: 0.1% (0.075% pagando con BNB). Subestimarla infla el backtest."),
        (("costs", "slippage"), "Slippage estimado", PCT, {"min": 0.0, "max": 1.0, "step": 0.01, "format": "%.3f"},
         "Diferencia típica entre el precio esperado y el ejecutado."),
    ]),
    ("Modo automático y filtro de calidad", [
        (("auto", "retrain_every_hours"), "Reentrenar cada (horas)", "int", {"min": 6, "max": 2160, "step": 6},
         "168 = una vez por semana."),
        (("auto", "min_history_days"), "Historia mínima de la moneda (días)", "int",
         {"min": 30, "max": 3650, "step": 30}, "Rechaza monedas demasiado nuevas."),
        (("auto", "min_quote_volume_24h"), "Volumen mínimo 24h (USDT)", "float",
         {"min": 0.0, "max": 1e10, "step": 1e6, "format": "%.0f"}, "Rechaza monedas poco líquidas."),
        (("auto", "gate", "min_auc"), "Filtro: AUC mínimo", "float", {"min": 0.5, "max": 0.8, "step": 0.005, "format": "%.3f"},
         "0.50 = azar. Bajarlo deja pasar modelos sin señal."),
        (("auto", "gate", "min_sharpe"), "Filtro: Sharpe mínimo", "float", {"min": -1.0, "max": 5.0, "step": 0.1},
         "Rentabilidad ajustada por riesgo del backtest fuera de muestra."),
        (("auto", "gate", "min_trades"), "Filtro: operaciones mínimas", "int", {"min": 1, "max": 1000, "step": 5},
         "Con pocas operaciones el resultado puede ser suerte."),
        (("auto", "gate", "max_drawdown"), "Filtro: peor drawdown permitido", PCT,
         {"min": -90.0, "max": -1.0, "step": 1.0}, "Valor negativo, p. ej. −25%."),
        (("auto", "gate", "min_total_return"), "Filtro: retorno total mínimo", PCT,
         {"min": -50.0, "max": 500.0, "step": 1.0}, "Del backtest fuera de muestra."),
        (("auto", "gate", "recent_days"), "Filtro: ventana reciente (días)", "int",
         {"min": 14, "max": 365, "step": 1}, "Además debe ser rentable en este periodo reciente."),
        (("auto", "gate", "min_recent_return"), "Filtro: retorno mínimo reciente", PCT,
         {"min": -20.0, "max": 100.0, "step": 0.5}, "0% = basta con no perder en la ventana reciente."),
    ]),
]

MODEL_FIELDS = {
    "lightgbm": [("n_estimators", "Árboles", "int", {"min": 50, "max": 3000, "step": 50}),
                 ("learning_rate", "Tasa de aprendizaje", "float", {"min": 0.001, "max": 0.5, "step": 0.005, "format": "%.3f"}),
                 ("num_leaves", "Hojas por árbol", "int", {"min": 4, "max": 256, "step": 1}),
                 ("min_child_samples", "Mínimo de muestras por hoja", "int", {"min": 5, "max": 2000, "step": 5})],
    "random_forest": [("n_estimators", "Árboles", "int", {"min": 50, "max": 3000, "step": 50}),
                      ("max_depth", "Profundidad máxima", "int", {"min": 2, "max": 50, "step": 1}),
                      ("min_samples_leaf", "Mínimo de muestras por hoja", "int", {"min": 1, "max": 2000, "step": 5})],
    "logistic": [("C", "Regularización C (menor = más simple)", "float", {"min": 0.001, "max": 100.0, "step": 0.01, "format": "%.3f"})],
}


def _mtime(p):
    return p.stat().st_mtime if p.exists() else 0.0


@st.cache_data(max_entries=4, show_spinner=False)
def cached_equity(tag: str, mtime: float):
    """Lee y reduce la curva de capital una sola vez por archivo (mtime cambia si se rehace el backtest)."""
    return pu.read_equity(tag, max_points=800)


def setup_row(cfg, key: str, help_: str, spot: bool = False):
    """Velas, cada cuánto decide y apalancamiento: los mismos selectores que al iniciar un bot."""
    from bot.config import seconds_label
    a, b, c, _ = st.columns([1, 1, 1, 1])
    tfs = ["15m", "30m", "1h", "2h", "4h", "6h", "12h", "1d"]
    tf = a.selectbox("Velas", tfs, index=tfs.index(cfg["timeframe"]) if cfg["timeframe"] in tfs else 4,
                     key=f"{key}_tf", help=help_)
    opts = pu.decision_options(tf)
    try:
        sec = pu.bot_decision(cfg, timeframe=tf)
        d0 = seconds_label(sec) if sec else "cierre"
    except SystemExit:
        d0 = "cierre"
    dec = b.selectbox("Decide cada", opts, index=opts.index(d0) if d0 in opts else 0, key=f"{key}_dec",
                      format_func=lambda d: "al cierre de cada vela" if d == "cierre" else d, help=help_)
    lev = c.select_slider("Apalancamiento (futuros)", options=list(range(1, 9)),
                          value=min(max(int(cfg["futures"]["leverage"]), 1), 8), format_func=lambda x: f"{x}x",
                          key=f"{key}_lev", disabled=spot,
                          help="Solo aplica en Futuros: en Spot no hay apalancamiento (siempre 1x). " + help_)
    if spot:
        c.caption("Spot no usa apalancamiento (1x). Elige Futuros para probar 2x-8x.")
    return tf, dec, (1 if spot else lev)


def levels_view(bots):
    """Stop, take y ganancia/pérdida máxima si cada bot entrara AHORA (en tiempo real)."""
    rows = []
    for b in bots:
        if not b["corriendo"]:
            continue
        lv = (pu.read_state(b["tag"]) or {}).get("niveles")
        if not lv:
            continue
        for name in ("largo", "corto"):
            d = lv.get(name)
            if not d:
                continue
            rows.append({
                "Moneda": b["moneda"], "Lado": name.capitalize(),
                "Hora": pd.Timestamp(lv["hora"]).tz_convert("America/Bogota").strftime("%H:%M:%S"),
                "Precio": f"{lv['precio']:.6g}",
                f"P (entra desde {lv.get('umbral', 0.52):.2f})": "—" if d["p"] is None else f"{d['p']:.3f}",
                "Stop": f"{d['stop']:.6g} ({d['stop_pct']:+.1f}%)",
                "Take": f"{d['take']:.6g} ({d['take_pct']:+.1f}%)",
                "Posición USDT": round(d["valor"], 2),
                "Ganancia máx (take)": f"+{d['gana']:.2f} ({d['gana_pct']:+.1f}%)",
                "Pérdida máx (stop)": f"-{d['pierde']:.2f} (-{d['pierde_pct']:.1f}%)",
                "Nota": d.get("nota", ""),
            })
    if rows:
        st.markdown("**Si entrara ahora** (se actualiza con el precio de cada ciclo; P cambia en cada decisión). "
                    "Es lo que haría el bot con sus reglas en cada lado, sea buena o mala entrada: solo entra "
                    "cuando P llega al umbral.")
        st.dataframe(pd.DataFrame(rows), hide_index=True, width="stretch")


def calc_rows(rows: pd.DataFrame, fee_rate: float, capital: float) -> pd.DataFrame:
    """Ganancia/pérdida con el take y el stop que pongas (comisión + deslizamiento de entrada y salida)."""
    out = []
    for _, r in rows.iterrows():
        side = 1 if str(r["Lado"]).lower().startswith("l") else -1
        px, take, stop, val = (float(r[k]) for k in ("Entrada", "Take", "Stop", "Posición USDT"))
        if min(px, take, stop, val) <= 0:
            out.append({"Lado": r["Lado"], "Aviso": "precios y posición deben ser > 0"})
            continue
        qty, fees = val / px, val * fee_rate * 2
        gain, loss = qty * (take - px) * side - fees, qty * (px - stop) * side + fees
        warn = []
        if (take - px) * side <= 0:
            warn.append("el take está del lado equivocado")
        if (px - stop) * side <= 0:
            warn.append("el stop está del lado equivocado")
        out.append({
            "Lado": r["Lado"],
            "Take vs entrada": f"{(take / px - 1) * 100:+.2f}%",
            "Stop vs entrada": f"{(stop / px - 1) * 100:+.2f}%",
            "Ganancia si llega al take": f"{gain:+.2f} USDT ({gain / capital * 100:+.1f}% del capital)",
            "Pérdida si salta el stop": f"{-loss:+.2f} USDT ({-loss / capital * 100:+.1f}% del capital)",
            "Ganancia / pérdida": f"{gain / loss:.2f}" if loss > 0 else "—",
            "Aciertos para empatar": f"{loss / (gain + loss) * 100:.0f}%" if gain > 0 and loss > 0 else "—",
            "Aviso": "; ".join(warn),
        })
    return pd.DataFrame(out)


def take_calculator():
    """Tabla editable: mueve el take (y si quieres el stop o el tamaño) y mira cuánto ganarías."""
    bots = [b for b in pu.list_bots(pu.read_config()) if b["corriendo"]]
    lvs = {b["moneda"] + (" (futuros)" if b["mercado"] == "futures" else " (spot)"): (b, (pu.read_state(b["tag"]) or {}))
           for b in bots}
    lvs = {k: v for k, v in lvs.items() if v[1].get("niveles")}
    st.subheader("Calculadora: mueve el take")
    if not lvs:
        st.info("Aparece cuando haya un bot corriendo con la versión nueva (reinícialo si no la ves).")
        return
    cfg = pu.read_config()
    c1, c2 = st.columns([2, 1])
    name = c1.selectbox("Bot", list(lvs), key="calc_bot")
    b, state = lvs[name]
    lv = state["niveles"]
    if c2.button("Traer precio actual", icon=":material/refresh:", key="calc_refresh", help="Vuelve a cargar el precio y los niveles del bot."):
        st.session_state.pop(f"calc_{b['tag']}", None)
    fee_rate = (cfg["futures"]["fee"] if b["mercado"] == "futures" else cfg["costs"]["fee"]) + cfg["costs"]["slippage"]
    capital = float(state.get("cash") or 0) or float(cfg["live"]["max_capital_quote"])
    base = pd.DataFrame([{
        "Lado": n.capitalize(), "Entrada": round(lv["precio"], 8), "Take": round(lv[n]["take"], 8),
        "Stop": round(lv[n]["stop"], 8), "Posición USDT": round(lv[n]["valor"], 2),
    } for n in ("largo", "corto") if lv.get(n)])
    st.caption(f"Valores iniciales: lo que haría el bot a las "
               f"{pd.Timestamp(lv['hora']).tz_convert('America/Bogota'):%H:%M:%S} (precio {lv['precio']:.6g}). "
               "Cambia Take, Stop, Entrada o Posición y la tabla de abajo se recalcula. El bot NO usa estos "
               "valores: es solo para calcular.")
    edited = st.data_editor(
        base, key=f"calc_{b['tag']}", hide_index=True, width="stretch", disabled=["Lado"],
        column_config={
            "Entrada": st.column_config.NumberColumn(format="%.6g"),
            "Take": st.column_config.NumberColumn(format="%.6g", help="Precio donde tomarías ganancia"),
            "Stop": st.column_config.NumberColumn(format="%.6g", help="Precio donde cortarías la pérdida"),
            "Posición USDT": st.column_config.NumberColumn(format="%.2f", min_value=0.0,
                                                           help="Valor de la posición (no el margen)"),
        })
    st.dataframe(calc_rows(edited, fee_rate, capital), hide_index=True, width="stretch")
    st.caption(f"Incluye comisión + deslizamiento de entrada y salida ({fee_rate * 100:.3f}% cada vez). "
               f"% sobre tu capital del bot ({capital:g} USDT). \"Aciertos para empatar\": qué % de veces tendría que "
               "llegar al take para no perder. Un take más lejos gana más, pero se alcanza menos seguido.")


def scan_setup_text(scan) -> str:
    """Con qué se evaluó el modelo en el último escaneo completo."""
    if "velas" not in scan:
        return "Modelo evaluado con la configuración por defecto de ese momento."
    d = scan["decide"].iloc[0]
    return (f"Modelo evaluado con velas de {scan['velas'].iloc[0]}, "
            f"{'decide al cierre de cada vela' if d == 'cierre' else 'decide cada ' + str(d)}, "
            + (f"apalancamiento {int(scan['apalancamiento'].iloc[0])}x, " if "apalancamiento" in scan
               and pd.notna(scan["apalancamiento"].iloc[0]) else "")
            + f"capital {float(scan['capital'].iloc[0]):g} USDT.")


def default_for(cfg, path, kind):
    """Valor a mostrar cuando la opción no está en un config.yaml viejo."""
    if path == ("strategy", "decide_every"):
        from bot.config import seconds_label
        sec = pu.bot_decision(cfg)
        return seconds_label(sec) if sec else "cierre"
    return False if kind == "bool" else None


def widget(kind, label, value, opts, help_, key):
    if kind == "bool":
        return st.toggle(label, bool(value), help=help_, key=key)
    if kind == "select":
        options = list(opts["options"])
        if value not in options:
            options.append(value)
        return st.selectbox(label, options, index=options.index(value), help=help_, key=key)
    if kind == "text":
        return st.text_input(label, str(value), help=help_, key=key).strip().upper()
    if kind == "slider":
        return st.slider(label, opts["min"], opts["max"], float(value), opts["step"], help=help_, key=key)
    if kind == "int":
        return int(st.number_input(label, opts["min"], opts["max"], int(value), opts["step"], help=help_, key=key))
    if kind == PCT:
        v = st.number_input(label + " (%)", float(opts["min"]), float(opts["max"]), float(value) * 100,
                            float(opts["step"]), format=opts.get("format", "%.2f"), help=help_, key=key)
        return round(v / 100, 6)
    return float(st.number_input(label, float(opts["min"]), float(opts["max"]), float(value), float(opts["step"]),
                                 format=opts.get("format", "%.2f"), help=help_, key=key))


# =========================================================================== pestañas
def load_css():
    css = Path(__file__).parent / "assets" / "estilo.css"
    if css.exists():
        st.markdown(f"<style>{css.read_text(encoding='utf-8')}</style>", unsafe_allow_html=True)


LOGO = ('<svg width="42" height="42" viewBox="0 0 34 34" aria-hidden="true">'
        '<rect x="7" y="9" width="6" height="14" rx="1.5" fill="#34C3A0"/><rect x="9.4" y="4" width="1.2" height="25" fill="#34C3A0"/>'
        '<rect x="20" y="13" width="6" height="11" rx="1.5" fill="#F2B64A"/><rect x="22.4" y="8" width="1.2" height="21" fill="#F2B64A"/>'
        '</svg>')


@st.cache_data(ttl=6 * 3600, show_spinner=False)
def cached_update_check() -> dict:
    """Revisa GitHub como mucho cada 6 horas (y en 4 s como máximo, para no frenar el panel)."""
    return pu.check_update(timeout=4)


def header():
    import html
    env = pu.env_status()
    ver = (Path(__file__).parent / "VERSION")
    ver = ver.read_text(encoding="utf-8").split()[0] if ver.exists() else "dev"
    keys = env["live_keys"] or env["demo_keys"] or env["testnet_keys"]
    chips = [("ok" if keys else "warn", "Binance", "conectado" if keys else "sin claves"),
             ("ok" if env["live_confirm"] else "", "Dinero real", "habilitado" if env["live_confirm"] else "apagado"),
             ("", "Versión", ver)]
    upd = cached_update_check()
    if upd.get("newer"):
        chips.append(("warn", "Actualización", f"{upd['remote']} disponible"))
    chip_html = "".join(f'<span class="bt-chip {c}">{html.escape(a)} <b>{html.escape(b)}</b></span>' for c, a, b in chips)
    st.markdown(f'<div class="bt-head"><div class="bt-brand">{LOGO}<div><p class="bt-title">Bot de trading</p>'
                f'<div class="bt-sub">Aprende de las velas, se prueba solo y opera únicamente si pasa el filtro.</div>'
                f'</div></div><div class="bt-status">{chip_html}</div></div>', unsafe_allow_html=True)


@st.fragment(run_every=15)
def cinta():
    """Bots en marcha con sus probabilidades frente al umbral (se actualiza sola)."""
    import html
    bots = [b for b in pu.list_bots(pu.read_config()) if b["corriendo"]]
    if not bots:
        st.markdown('<p class="bt-empty">No hay bots en marcha. Inicia uno en la pestaña Bots.</p>',
                    unsafe_allow_html=True)
        return
    cards = []
    for b in bots:
        stt = pu.read_state(b["tag"]) or {}
        lv = stt.get("niveles") or {}
        th = float(lv.get("umbral", 0.52))
        mode = f"{b.get('velas', '')}, {b['decide'] or 'decide al cierre'}, {b['modo']}"
        rows, note, cls = "", "", ""
        for side, lab, css in (("largo", "Largo", "long"), ("corto", "Corto", "short")):
            p = (lv.get(side) or {}).get("p")
            if p is None:
                continue
            rows += (f'<div class="bt-meter"><span>{lab}</span><div class="bt-bar {css}">'
                     f'<i style="width:{max(0.0, min(1.0, p)) * 100:.0f}%"></i><u style="left:{th * 100:.0f}%"></u></div>'
                     f'<span class="bt-val">{p:.3f}</span></div>')
        if b["en_posicion"]:
            note, cls = f"En posición {b['lado'].lower()}", "on"
        elif b["filtro"] is False:
            note = "Observación: no pasó el filtro, no abre operaciones"
        elif not rows:
            note = "Reinícialo para ver sus probabilidades aquí"
        else:
            best = max((lv.get(k) or {}).get("p") or 0 for k in ("largo", "corto"))
            note, cls = (("Señal: entraría ahora", "on") if best >= th
                         else (f"Esperando: le falta {th - best:.3f} para entrar", ""))
        cards.append(f'<div class="bt-bot{" signal" if cls else ""}"><div class="bt-bot-top">'
                     f'<span class="bt-coin">{html.escape(b["moneda"])}</span>'
                     f'<span class="bt-mode">{html.escape(mode)}</span></div>{rows}'
                     f'<div class="bt-note {cls}">{html.escape(note)}</div></div>')
    st.markdown(f'<div class="bt-cinta">{"".join(cards)}</div>', unsafe_allow_html=True)


load_css()
header()
cinta()
running = [b["moneda"] for b in pu.list_bots(pu.read_config()) if b["corriendo"]]

_env0 = pu.env_status()
if not (_env0["live_keys"] or _env0["demo_keys"] or _env0["testnet_keys"]):
    st.info("Primero conecta tu cuenta de Binance en la pestaña **Conexión** (2 minutos). Mientras tanto "
            "puedes usar el Escáner y el Backtest, y bots en modo dry-run (simulado).")
tab_scan, tab_params, tab_bots, tab_bt, tab_conn = st.tabs(
    ["Escáner", "Parámetros", "Bots", "Backtest", "Conexión"])

# --------------------------------------------------------------------------- escáner
with tab_scan:
    cfg = pu.read_config()
    st.write("Revisa **qué monedas son factibles de operar hoy** con criterios objetivos. "
             "No predice precios: indica dónde las condiciones de mercado y el modelo son razonables.")
    c1, c2, c3 = st.columns([2, 2, 1])
    sc_capital = c3.number_input("Capital (USDT)", 5.0, 1_000_000.0, float(cfg["live"]["max_capital_quote"]), 10.0,
                                 key="sc_cap", help="Con cuánto operaría cada bot. Decide qué órdenes mínimas caben "
                                 "y con qué capital se hace el backtest del filtro de calidad.")
    sc_market_label = c1.radio("Mercado", ["Spot", "Futuros"],
                               horizontal=True, key="sc_mk")
    sc_market = "spot" if sc_market_label == "Spot" else "futures"
    sc_tf, sc_dec, sc_lev = setup_row(cfg, "sc", "El escaneo completo evalúa el modelo con esto. Usa lo mismo que "
                                                   "vas a usar en el bot: con otra combinación es otro modelo y "
                                                   "puede no aprobar.", spot=sc_market == "spot")
    sc_mode = c2.radio("Tipo de escaneo", ["Rápido (~1 min)", "Completo (5-15 min)"], horizontal=True,
                       help="Rápido: liquidez, spread, volatilidad, antigüedad, funding y orden mínima. "
                            "Completo: además entrena y evalúa el modelo en las factibles (filtro de calidad).")
    with st.expander("Criterios (se ajustan en config: sección scanner)"):
        scc = cfg["scanner"]
        st.markdown(
            f"- Se revisan las **{scc['top_by_volume']}** monedas con más volumen (sin stablecoins ni tokens apalancados)\n"
            f"- **Liquidez:** volumen 24h ≥ {scc['min_quote_volume_24h'] / 1e6:.0f}M USDT\n"
            f"- **Spread:** ≤ {scc['max_spread_pct']}%\n"
            f"- **Volatilidad útil:** ATR entre {scc['atr_pct_range'][0]}% y {scc['atr_pct_range'][1]}% por vela "
            f"({cfg['timeframe']}). Por debajo, las comisiones se comen el movimiento; por encima, es errática\n"
            f"- **Antigüedad:** ≥ {scc['min_history_days']} días de historia\n"
            f"- **Orden mínima** del exchange ≤ lo que tu capital permite por operación\n"
            f"- **Futuros:** |funding| ≤ {scc['max_abs_funding_8h'] * 100:.3f}% cada 8h\n"
            f"- **Completo:** pasa el filtro de calidad del modelo (las {scc['max_full_evaluations']} factibles con más "
            f"volumen): rentable en todo el backtest **y** en los últimos {cfg['auto']['gate'].get('recent_days', 90)} días. "
            "Se ordenan por rentabilidad reciente\n"
            f"- Con el capital elegido arriba se descartan las monedas cuya orden mínima no cabe, y el backtest del "
            "filtro se hace con ese capital")
    busy = pu.scan_running(sc_market)
    if st.button("Escanear ahora", type="primary", icon=":material/search:", disabled=bool(busy)):
        full = sc_mode.startswith("Completo")
        try:
            pu.start_scan(sc_market, full=full, capital=sc_capital, timeframe=sc_tf, decision=sc_dec,
                          lev=sc_lev if sc_market == "futures" else None)
            st.session_state.pop("scan_out", None)
            st.rerun()
        except RuntimeError as e:
            st.error(str(e))
    if full_heavy := (sc_mode.startswith("Completo") and sc_dec not in ("cierre",) and
                      pu.bot_decision(cfg, sc_dec, sc_tf) and pu.bot_decision(cfg, sc_dec, sc_tf) < 3600):
        st.caption("Con decisiones de menos de 1 hora cada moneda baja ~3 años de velas finas y entrena con cientos "
                   "de miles de muestras: el escaneo completo puede tardar 3-6 min por moneda. Corre en segundo plano: "
                   "puedes seguir usando el panel.")

    @st.fragment(run_every=5 if busy else None)
    def scan_status():
        info = pu.scan_running(sc_market)
        if not info:
            if busy:          # acaba de terminar: recarga todo para mostrar el resultado
                st.rerun()
            return
        prog = pu.scan_progress(sc_market) or {}
        done, total, coin = prog.get("hechas", 0), prog.get("total", 0), prog.get("moneda")
        start = pd.Timestamp(info["inicio"])
        mins = (pd.Timestamp.now() - start).total_seconds() / 60
        if total:
            eta = f"; quedan ~{mins / done * (total - done):.0f} min" if done else ""
            st.progress(done / total, text=f"Escaneo completo: {done} de {total} monedas evaluadas"
                                            + (f", ahora {coin}" if coin else "") + f" ({mins:.0f} min{eta})")
        else:
            st.progress(0.0, text=f"Revisando liquidez y spreads de las monedas ({mins:.0f} min)...")
        c1, c2 = st.columns([1, 4])
        if c1.button("Cancelar escaneo", icon=":material/close:", key="scan_cancel"):
            pu.stop_scan(sc_market)
            st.rerun(scope="app")
        with c2.popover("Ver detalle"):
            st.code(pu.scan_log_tail(sc_market), language=None)

    scan_status()

    scan = pu.read_scan(sc_market)
    if scan is None:
        st.info("Todavía no hay escaneos para este mercado. Pulsa **Escanear ahora**.")
    else:
        when = pd.Timestamp(scan["escaneado"].iloc[0]).tz_convert("America/Bogota")
        n_ok = int(scan["factible"].sum())
        has_model = "filtro" in scan and scan["filtro"].notna().any()
        partial = scan["parcial"].dropna().iloc[0] if "parcial" in scan and scan["parcial"].notna().any() else None
        st.markdown(f"**Último escaneo:** {when:%Y-%m-%d %H:%M} · **{n_ok} de {len(scan)}** factibles"
                    + (f" · *parcial: {partial} evaluadas*" if partial else ""))
        if partial and not busy:
            st.caption("Ese escaneo se interrumpió: se muestran las monedas que alcanzó a evaluar.")
        if "filtro" in scan and scan["filtro"].notna().any():
            st.caption(scan_setup_text(scan) + " Un bot con otras velas, otro tiempo de decisión u otro capital "
                       "es otro modelo: vuelve a pasar el filtro al iniciarlo y puede no aprobar.")
        if has_model:
            winners = scan.loc[scan["filtro"] == "aprobado", "moneda"].tolist()
            if winners:
                st.success("El modelo muestra ventaja hoy en: **" + ", ".join(winners) + "**")
            else:
                st.warning("Ninguna moneda pasó el filtro de calidad hoy. Es una respuesta válida: "
                           "mejor no operar con dinero real que operar sin ventaja. Para practicar, "
                           "puedes iniciar una en dry-run en modo práctica (abajo).")
        view = pd.DataFrame({
            "Moneda": scan["moneda"],
            "Factible": scan["factible"].map({True: "✔", False: "✘"}),
            "Por qué no es factible": scan["motivo"],
            "Volumen 24h (M)": (scan["volumen_24h"] / 1e6).round(1),
            "ATR %": pd.to_numeric(scan["atr_%"], errors="coerce").round(2),
            "Spread %": pd.to_numeric(scan["spread_%"], errors="coerce").round(3),
            "Días de historia": scan["historia_dias"],
            "Cambio 30d %": pd.to_numeric(scan["ret_30d_%"], errors="coerce").round(1),
        })
        if "funding_8h_%" in scan:
            view["Funding 8h %"] = pd.to_numeric(scan["funding_8h_%"], errors="coerce").round(4)
        if has_model:
            view["Modelo"] = scan["filtro"].fillna("—")
            if "motivo_modelo" in scan:   # por qué el modelo no la aprobó (escaneos viejos no lo tienen)
                view["Por qué no aprueba"] = [
                    (m if isinstance(m, str) and f != "aprobado" else "—") if pd.notna(f) else ("no evaluada: fuera "
                    "de las primeras por volumen" if fac else "—")
                    for f, m, fac in zip(scan["filtro"], scan["motivo_modelo"], scan["factible"])]
            for col, name in (("ret_reciente_%", f"Ret. {cfg['auto']['gate'].get('recent_days', 90)}d %"),
                              ("retorno_%", "Retorno total %"), ("sharpe", "Sharpe"), ("auc", "AUC"),
                              ("max_dd_%", "Max DD %"), ("lados", "Lados")):
                if col not in scan:
                    continue
                view[name] = (scan[col].fillna("") if col == "lados"
                              else pd.to_numeric(scan[col], errors="coerce"))
        st.dataframe(view, hide_index=True, width="stretch")

        options = (scan.loc[scan["filtro"] == "aprobado", "moneda"].tolist() if has_model else []) or \
            scan.loc[scan["factible"], "moneda"].tolist()
        if options:
            st.markdown("**Practicar con una de ellas** (dry-run: precios reales, dinero simulado)")
            c1, c2, c3 = st.columns([2, 1, 1])
            pick = c1.selectbox("Moneda", options, label_visibility="collapsed")
            approved = has_model and pick in scan.loc[scan["filtro"] == "aprobado", "moneda"].tolist()
            if not approved:
                c3.caption("Modo práctica: operará aunque no pase el filtro (dinero simulado).")
            if c2.button("▶️ Iniciar en dry-run"):
                try:
                    pid = pu.start_bot(cfg, pick, "dry-run", float(cfg["live"]["max_capital_quote"]),
                                       market=sc_market, ignore_gate=not approved)
                    st.success(f"Bot de {pick} ({sc_market_label}) iniciado en dry-run (proceso {pid}). "
                               "Síguelo en la pestaña Bots.")
                except RuntimeError as e:
                    st.error(str(e))
    if not busy and pu.scan_log_tail(sc_market) and ("Error" in pu.scan_log_tail(sc_market, 200) or scan is None):
        with st.expander("Salida del último escaneo"):
            st.code(pu.scan_log_tail(sc_market, 120), language=None)

# --------------------------------------------------------------------------- parámetros
with tab_params:
    cfg = pu.read_config()
    original = copy.deepcopy(cfg)
    new = copy.deepcopy(cfg)

    with st.form("params"):
        for title, fields in SECTIONS:
            with st.expander(title, expanded=title in ("Estrategia", "Riesgo", "Futuros y apalancamiento")):
                cols = st.columns(2)
                for i, (path, label, kind, opts, help_) in enumerate(fields):
                    with cols[i % 2]:
                        pu.set_in(new, path, widget(kind, label, pu.get_in(cfg, path, default_for(cfg, path, kind)), opts, help_,
                                                    key="p_" + ".".join(path)))

        with st.expander("Etiqueta de entrenamiento (triple barrera)"):
            lab = cfg["label"]
            synced = (lab["take_mult"], lab["stop_mult"], lab["horizon"]) == (
                cfg["strategy"]["atr_take_mult"], cfg["strategy"]["atr_stop_mult"], cfg["strategy"]["max_hold_bars"])
            sync = st.checkbox("Usar el mismo stop, take y horizonte de la estrategia (recomendado)", value=synced,
                               help="Así el modelo aprende exactamente lo que el bot va a hacer.")
            c1, c2, c3 = st.columns(3)
            with c1:
                h = widget("int", "Horizonte (velas)", lab["horizon"], {"min": 1, "max": 500, "step": 1}, None, "l_h")
            with c2:
                tm = widget("float", "Take (× ATR)", lab["take_mult"], {"min": 0.5, "max": 15.0, "step": 0.25}, None, "l_t")
            with c3:
                sm = widget("float", "Stop (× ATR)", lab["stop_mult"], {"min": 0.5, "max": 10.0, "step": 0.25}, None, "l_s")
            if sync:
                s = new["strategy"]
                h, tm, sm = s["max_hold_bars"], s["atr_take_mult"], s["atr_stop_mult"]
            new["label"]["horizon"], new["label"]["take_mult"], new["label"]["stop_mult"] = int(h), tm, sm

        with st.expander("Modelo de machine learning"):
            types = ["lightgbm", "random_forest", "logistic"]
            mtype = st.selectbox("Tipo de modelo", types, index=types.index(cfg["model"]["type"]),
                                 help="lightgbm: recomendado. random_forest: más estable. "
                                      "logistic: línea base para comparar.")
            new["model"]["type"] = mtype
            new["model"]["n_splits"] = widget("int", "Particiones walk-forward", cfg["model"]["n_splits"],
                                              {"min": 2, "max": 20, "step": 1},
                                              "Cuántos bloques de prueba fuera de muestra.", "m_splits")
            for kind_name, fields in MODEL_FIELDS.items():
                st.markdown(f"**{kind_name}**" + (" (en uso)" if kind_name == mtype else ""))
                cols = st.columns(len(fields))
                for col, (k, label, kind, opts) in zip(cols, fields):
                    with col:
                        new["model"][kind_name][k] = widget(kind, label, cfg["model"][kind_name][k], opts, None,
                                                            key=f"m_{kind_name}_{k}")

        errors, warnings = pu.validate(new)
        submitted = st.form_submit_button("Guardar cambios", type="primary", icon=":material/save:")

    if submitted:
        if errors:
            for e in errors:
                st.error(e)
        else:
            backup = pu.save_config(new)
            st.success(f"Guardado. Copia anterior en {backup.name if backup else '—'}.")
            if pu.needs_retrain(original, new):
                st.warning("Cambiaste la etiqueta, el modelo o la temporalidad: los modelos actuales ya no "
                           "corresponden. Se reentrenarán al iniciar cada bot (o usa la pestaña Backtest).")
                for p in pu.MODEL_DIR.glob("*.joblib"):
                    p.replace(p.with_suffix(".joblib.old"))
            if running:
                st.info("Reinicia los bots que están corriendo para que usen los nuevos parámetros.")
    for w in warnings:
        st.warning(w)

    with st.popover("↩️ Restaurar valores por defecto"):
        st.write("Vuelve a la configuración original del proyecto (se guarda copia de la actual).")
        if st.button("Sí, restaurar"):
            pu.restore_defaults()
            for k in [k for k in st.session_state if k.startswith(("p_", "l_", "m_"))]:
                del st.session_state[k]
            st.rerun()

# --------------------------------------------------------------------------- bots
with tab_bots:
    cfg = pu.read_config()
    env = pu.env_status()

    st.subheader("Iniciar un bot")
    v0, v1, v2, v3 = st.columns([1, 1, 1, 1])
    shorts = " + cortos" if cfg["futures"]["allow_short"] else ""
    market_label = v0.radio("Mercado", ["Spot", f"Futuros{shorts}"], horizontal=True, key="start_mk",
                            help="Spot: solo compra, sin apalancamiento. Futuros: perpetuos con apalancamiento.")
    market = "spot" if market_label == "Spot" else "futures"
    tf_opts = ["15m", "30m", "1h", "2h", "4h", "6h", "12h", "1d"]
    bot_tf = v1.selectbox("Velas", tf_opts, index=tf_opts.index(cfg["timeframe"]) if cfg["timeframe"] in tf_opts else 4,
                          help="Tamaño de la vela con la que decide este bot. Cada combinación de velas y tiempo de "
                               "decisión es un bot distinto que se entrena y pasa el filtro por separado.")
    d_opts = pu.decision_options(bot_tf)
    try:
        from bot.config import seconds_label
        sec = pu.bot_decision(cfg, timeframe=bot_tf)
        d_default = seconds_label(sec) if sec else "cierre"
    except SystemExit:
        d_default = "cierre"
    decision = v2.selectbox(
        "Decide cada", d_opts, index=d_opts.index(d_default) if d_default in d_opts else 0,
        format_func=lambda d: "al cierre de cada vela" if d == "cierre" else d,
        help="Por debajo de 5 min (1m, 30s, 15s) el filtro se prueba decidiendo cada 5 min (no hay datos más finos "
             "para el backtest); en vivo arma la vela hasta ese segundo con velas de 1m y el precio actual. "
             "La primera vez con decisiones de minutos baja ~3 años de velas de 5m (varios minutos).")
    lev = v3.select_slider("Apalancamiento", options=list(range(1, 9)),
                           value=min(max(int(cfg["futures"]["leverage"]), 1), 8), format_func=lambda x: f"{x}x",
                           key="start_lev", disabled=market == "spot",
                           help="Solo en futuros (en spot es 1x). No cambia cuánto pierdes si salta el stop (~1% del "
                                "capital): solo cuánto margen se bloquea. Más apalancamiento = liquidación más cerca "
                                "(a 8x, ~12% del precio): el bot descarta las entradas cuya liquidación quede cerca del "
                                "stop. Cambiarlo vuelve a evaluar el filtro.")
    _scan = pu.read_scan(market)
    if _scan is not None and "velas" in _scan and "filtro" in _scan and _scan["filtro"].notna().any():
        _lev_scan = int(_scan["apalancamiento"].iloc[0]) if "apalancamiento" in _scan else None
        _mine = (bot_tf, decision) + ((lev,) if market == "futures" and _lev_scan else ())
        _theirs = (_scan["velas"].iloc[0], str(_scan["decide"].iloc[0])) + (
            (_lev_scan,) if market == "futures" and _lev_scan else ())
        if _mine != _theirs:
            _fmt = lambda t: (f"velas {t[0]}, decide " + ("al cierre" if t[1] == "cierre" else f"cada {t[1]}")
                              + (f", {t[2]}x" if len(t) > 2 else ""))
            st.info(f"Ojo: tu último escaneo completo de {'futuros' if market == 'futures' else 'spot'} probó "
                    f"**{_fmt(_theirs)}**, y aquí elegiste **{_fmt(_mine)}**. Las monedas que salieron "
                    "\"aprobado\" en el escáner lo fueron con aquella combinación; con esta, el bot se vuelve a "
                    "evaluar al iniciar y podría quedar en observación. Para estar seguro, escanea con la misma "
                    "combinación o usa la pestaña Backtest.")
    with st.form("start"):
        c1, c3, c4 = st.columns([2, 2, 1])
        symbol = c1.text_input("Moneda", cfg["symbol"], help="Por ejemplo SOL/USDT, ETH/USDT").strip().upper()
        mode = c3.radio("Modo", ["dry-run", "testnet", "live"], horizontal=True,
                        help="dry-run: simulado · testnet: dinero ficticio (spot: testnet; futuros: Demo "
                             "Trading de Binance) · live: DINERO REAL")
        capital = c4.number_input("Capital (USDT)", 5.0, 1_000_000.0, float(cfg["live"]["max_capital_quote"]), 10.0)
        confirm = st.checkbox("Entiendo que en modo live el bot opera con dinero real y puedo perderlo"
                              " (con apalancamiento, más rápido)")
        practice = st.checkbox("Modo práctica: operar aunque el modelo NO pase el filtro de calidad "
                               "(solo dry-run y testnet, con dinero simulado)")
        go = st.form_submit_button("Iniciar bot", type="primary", icon=":material/play_arrow:")
    if go:
        problems = []
        if "/" not in symbol:
            problems.append("Formato de moneda inválido (usa MONEDA/USDT).")
        if mode == "testnet" and market == "spot" and not env["testnet_keys"]:
            problems.append("Faltan TESTNET_API_KEY / TESTNET_API_SECRET en el archivo .env.")
        if mode == "testnet" and market == "futures" and not env["demo_keys"]:
            problems.append("Faltan DEMO_API_KEY / DEMO_API_SECRET (Binance Demo Trading) en el archivo .env.")
        if mode == "live":
            if not env["live_keys"]:
                problems.append("Faltan LIVE_API_KEY / LIVE_API_SECRET en el archivo .env.")
            if not env["live_confirm"]:
                problems.append("Falta LIVE_TRADING_CONFIRM=SI_ENTIENDO_EL_RIESGO en el archivo .env.")
            if not confirm:
                problems.append("Marca la casilla de confirmación de dinero real.")
            if practice:
                problems.append("El modo práctica no está permitido con dinero real.")
        st_prev = pu.read_state(pu.tag_for(cfg, symbol, market, decision, bot_tf))
        if st_prev and st_prev.get("mode") and st_prev["mode"] != mode:
            problems.append(f"El estado guardado de {symbol} es de modo '{st_prev['mode']}'. "
                            "Usa 'Reiniciar estado' abajo antes de cambiar de modo.")
        if problems:
            for p in problems:
                st.error(p)
        else:
            try:
                pid = pu.start_bot(cfg, symbol, mode, capital, live_confirmed=confirm, market=market,
                                   ignore_gate=practice, decision=decision, timeframe=bot_tf,
                                   lev=lev if market == "futures" else None)
                st.success(f"Bot de {symbol} ({market_label}) iniciado en {mode} (proceso {pid}). La primera vez descarga datos "
                           "y entrena: puede tardar unos minutos. Mira su ventana o el log.")
            except RuntimeError as e:
                st.error(str(e))

    with st.expander("Probar conexión con el exchange (solo lectura, no opera)", icon=":material/cable:"):
        c0, c1, c2 = st.columns([2, 2, 2])
        ck_symbol = c0.text_input("Moneda a probar", "DOGE/USDT", key="ck_sym").strip().upper()
        ck_mode = c1.radio("Cuenta", ["live", "testnet"], horizontal=True, key="ck_mode")
        ck_market = c2.radio("Mercado", ["futures", "spot"], horizontal=True, key="ck_mk")
        if st.button("Probar conexión", key="ck_btn"):
            with st.spinner("Conectando..."):
                st.code(pu.run_check_cmd(ck_symbol, ck_market, ck_mode), language=None)
        st.caption(f"Dominio de la API: {cfg.get('api_domain', 'binance.com')}.")

    with st.expander("Estado del archivo .env (las claves nunca se muestran)"):
        st.write({"Archivo .env existe": env["env_exists"], "Claves testnet (spot)": env["testnet_keys"],
                  "Claves demo (futuros)": env["demo_keys"], "Claves live": env["live_keys"],
                  "Confirmación live": env["live_confirm"]})

    auto_refresh = st.toggle("Actualizar automáticamente cada 10 s", value=False)

    @st.fragment(run_every=10 if auto_refresh else None)
    def bots_view():
        all_bots = pu.list_bots(pu.read_config())
        st.subheader("Bots")
        if not all_bots:
            st.info("Todavía no hay bots. Inicia uno arriba.")
            return
        stopped = [b for b in all_bots if not b["corriendo"]]
        f1, f2 = st.columns([1, 2])
        show_all = f1.toggle("Mostrar también los detenidos", value=False, key="show_stopped",
                             help=f"{len(stopped)} detenidos ocultos." if stopped else None)
        bots = all_bots if show_all else [b for b in all_bots if b["corriendo"]]
        if stopped and show_all:
            with f2.popover(f"Quitar de la lista los detenidos ({len(stopped)})", icon=":material/inventory_2:"):
                st.write("Mueve su estado y su modelo a la carpeta **archivo** (no se borra nada y no toca "
                         "Binance). Los que tengan una posición registrada no se tocan. Si vuelves a iniciar "
                         "uno, aprende de nuevo.")
                if st.button("Sí, quitarlos", key="archive_all"):
                    done, skipped = 0, []
                    for b in stopped:
                        try:
                            done += pu.archive_bot(b["tag"]) is not None
                        except RuntimeError as e:
                            skipped.append(f"{b['moneda']} ({e})")
                    st.toast(f"{done} bots quitados de la lista" + (f"; sin tocar: {', '.join(skipped)}" if skipped else ""))
                    st.rerun()
        if not bots:
            st.info("No hay bots corriendo. Activa «Mostrar también los detenidos» para ver los demás.")
            return
        def _p(b, key):
            lv = (pu.read_state(b["tag"]) or {}).get("niveles") if b["corriendo"] else None
            d = (lv or {}).get(key) or {}
            return "—" if d.get("p") is None else f"{d['p']:.3f}"

        table = pd.DataFrame([{
            "Moneda": b["moneda"],
            "P(largo)": _p(b, "largo"), "P(corto)": _p(b, "corto"),
            "Mercado": ("Futuros" if b["mercado"] == "futures" else "Spot"),
            "Velas": b.get("velas", "") + (f" · {b['decide']}" if b["decide"] else ""),
            "Corriendo": "En marcha" if b["corriendo"] else "Detenido", "Modo": b["modo"],
            "Estado": b["estado"], "Capital USDT": b["capital"], "En posición": b["lado"] or "No",
            "Operaciones": b["operaciones"], "PnL USDT": round(b["pnl"], 2),
            "Filtro": {True: "✔ aprobado", False: "✘ observación", None: "—"}[b["filtro"]],
            "Por qué no aprueba": b.get("por_que") or "—",
        } for b in bots])
        st.dataframe(table, hide_index=True, width="stretch")
        levels_view(bots)

        for b in bots:
            tag = b["tag"]
            mk = (("futuros" if b["mercado"] == "futures" else "spot") + f", velas {b.get('velas', '')}"
                  + (f", {b['decide']}" if b["decide"] else ""))
            with st.expander(f"{'🟢' if b['corriendo'] else '⚪'} {b['moneda']} ({mk}) — detalle"):
                c1, c2, c3, c4 = st.columns(4)
                if c1.button("Detener", icon=":material/stop_circle:", key=f"stop_{tag}", disabled=not b["corriendo"],
                             help="Se detiene en su siguiente ciclo; la posición queda abierta."):
                    pu.request_stop_tag(tag)
                    st.toast(f"Orden de parada enviada a {b['moneda']}")
                panic_ok = c2.checkbox("confirmar", key=f"pc_{tag}", disabled=not b["corriendo"])
                if c2.button("Vender y detener", icon=":material/sell:", key=f"panic_{tag}", disabled=not (b["corriendo"] and panic_ok)):
                    pu.request_stop_tag(tag, panic=True)
                    st.toast(f"{b['moneda']}: venderá su posición y se detendrá")
                if c3.button("Forzar cierre", icon=":material/dangerous:", key=f"kill_{tag}", disabled=not b["corriendo"],
                             help="Mata el proceso al instante. Úsalo solo si no responde a 'Detener'."):
                    pu.force_kill(tag)
                    st.toast("Proceso terminado")
                if not b["corriendo"] and st.button("Quitar de la lista", icon=":material/inventory_2:", key=f"arch_{tag}",
                                                    help="Mueve su estado y modelo a la carpeta archivo. No toca Binance."):
                    try:
                        pu.archive_bot(tag)
                        st.toast(f"{b['moneda']} quitado de la lista")
                        st.rerun()
                    except RuntimeError as e:
                        st.error(str(e))
                if c4.button("Reiniciar estado", icon=":material/restart_alt:", key=f"reset_{tag}", disabled=b["corriendo"],
                             help="Archiva el estado (saldo y posición registrados) para empezar de cero, "
                                  "p. ej. al pasar de dry-run a testnet. No vende nada en el exchange."):
                    dest = pu.reset_state(tag)
                    st.toast(f"Estado archivado en {dest.name}" if dest else "No había estado")

                hist_p = pu.LOG_DIR / f"{tag}_niveles.csv"
                if hist_p.exists():
                    with st.popover("Historial de stop y take", icon=":material/history:"):
                        h = pd.read_csv(hist_p).tail(30).iloc[::-1]
                        h["hora"] = pd.to_datetime(h["hora"]).dt.tz_convert("America/Bogota").dt.strftime("%d/%m %H:%M")
                        st.dataframe(h.round(6), hide_index=True)
                        st.caption(f"Últimas 30 de {hist_p.name} (en la carpeta logs; se abre con Excel).")
                state = pu.read_state(tag) or {}
                pos = state.get("position") or {}
                if (pos.get("qty") or 0) > 0:
                    lev_txt = f" · {pos.get('leverage', 1):g}x · liquidación ~{pos['liq']:.4f}" if pos.get("liq") else ""
                    st.markdown(f"**Posición abierta ({b['lado']}):** {pos['qty']:.6f} @ {pos['entry']:.4f} · "
                                f"stop {pos['stop']:.4f} · take {pos['take']:.4f} · {pos['bars_held']} velas{lev_txt}")
                if state.get("heartbeat"):
                    st.caption(f"Último latido: {pd.Timestamp(state['heartbeat']).tz_convert('America/Bogota'):%Y-%m-%d %H:%M:%S}")

                gate = pu.read_gate(tag)
                if gate:
                    st.markdown(f"**Filtro de calidad:** {'✔ APROBADO' if gate['passed'] else '✘ NO APROBADO (observación)'}"
                                f" · modelo {gate.get('model_type')} entrenado "
                                f"{pd.Timestamp(gate['trained_at']).tz_convert('America/Bogota'):%Y-%m-%d %H:%M}")
                    if gate.get("explicacion"):
                        with st.container(border=True):
                            st.markdown(pu.explain_md(gate["explicacion"]))
                    with st.expander("Detalle del filtro"):
                        st.markdown("\n".join(f"- {'✔' if ok else '✘'} {k}" for k, ok in gate["checks"].items()))

                trades = state.get("trades") or []
                if trades:
                    st.markdown("**Operaciones del bot**")
                    st.dataframe(pd.DataFrame(trades).iloc[::-1], hide_index=True, width="stretch")
                log_text = pu.tail_log(tag)
                if log_text:
                    st.markdown("**Log (últimas líneas)**")
                    st.code(log_text, language=None)

    bots_view()
    take_calculator()

# --------------------------------------------------------------------------- backtest
with tab_bt:
    cfg = pu.read_config()
    st.write("Descarga los datos de la moneda, entrena con validación walk-forward y simula las operaciones "
             "fuera de muestra con los **parámetros guardados**. No toca el modelo que usan los bots.")
    c1, c2, c4, c3 = st.columns([3, 2, 1, 1])
    bt_symbol = c1.text_input("Moneda a probar", cfg["symbol"], key="bt_sym").strip().upper()
    bt_capital = c4.number_input("Capital (USDT)", 5.0, 1_000_000.0, float(cfg["live"]["max_capital_quote"]), 10.0,
                                 key="bt_cap", help="Capital con el que se simula (el mismo que usarías en el bot).")
    bt_market_label = c2.radio("Mercado", ["Spot", "Futuros"], horizontal=True, key="bt_mk")
    bt_market = "spot" if bt_market_label == "Spot" else "futures"
    bt_tf, bt_dec, bt_lev = setup_row(cfg, "bt", "Igual que al iniciar el bot: prueba exactamente la combinación "
                                                 "que vas a usar.", spot=bt_market == "spot")
    dl = c3.checkbox("Actualizar datos", value=True, help="Requiere internet. Desmárcalo para repetir rápido.")
    if st.button("Ejecutar backtest", type="primary", icon=":material/science:"):
        with st.spinner(f"Descargando y evaluando {bt_symbol}... (puede tardar 1-3 minutos)"):
            st.session_state["bt_out"] = pu.run_backtest_cmd(bt_symbol, download=dl, market=bt_market,
                                                             capital=bt_capital, timeframe=bt_tf, decision=bt_dec,
                                                             lev=bt_lev if bt_market == "futures" else None)
            st.session_state["bt_sym_done"] = (bt_symbol, bt_market, bt_dec, bt_tf)

    if "bt_out" in st.session_state:
        tag = pu.tag_for(cfg, *st.session_state["bt_sym_done"])
        out = st.session_state["bt_out"]
        if "=== Backtest" in out:
            report = out[out.find("=== Backtest"):]
            for cut in ("=== En palabras", "Operaciones guardadas"):
                if cut in report:
                    report = report[:report.find(cut)]
            report = report.rstrip()
        else:  # algo falló: muestra el final de la salida, donde está el error
            report = out[-3000:]
        exp_p = pu.DATA_DIR / f"{tag}_explicacion.md"
        if "=== En palabras" in out and exp_p.exists():
            with st.container(border=True):
                st.markdown(exp_p.read_text(encoding="utf-8"))
            with st.expander("Reporte con los números", expanded=False):
                st.code(report, language=None)
        else:
            st.code(report, language=None)
        eq = cached_equity(tag, _mtime(pu.DATA_DIR / f"{tag}_equity.csv"))
        if eq is not None and st.toggle("Mostrar gráfico de capital", value=True, key="bt_chart"):
            st.markdown("**Capital: bot vs comprar y mantener (USDT)**")
            st.line_chart(eq.rename(columns={"equity": "Bot", "buy_hold": "Buy & hold"}), height=300)
            st.caption(f"{len(eq)} puntos (reducido para que el panel no se cuelgue).")
        tr = pu.read_trades(tag)
        if tr is not None and len(tr):
            st.markdown(f"**Operaciones simuladas ({len(tr)})**" + (" — se muestran las últimas 300" if len(tr) > 300 else ""))
            st.dataframe(tr.iloc[::-1].head(300), hide_index=True, width="stretch")
        with st.expander("Salida completa"):
            st.code(out[-20000:], language=None)


# --------------------------------------------------------------------------- compartir velas
with tab_bt:
    st.divider()
    st.subheader("Compartir velas con otra instalación del bot")
    st.caption("Las velas son datos públicos de Binance: pasarlas ahorra la descarga (las de 5 min tardan "
               "minutos). No llevan claves, modelos, posiciones ni operaciones. Cada bot vuelve a aprender y a pasar "
               "el filtro con sus propios parámetros, así que el resultado no depende de quién descargó las velas.")
    files = pu.candle_files()
    e1, e2 = st.columns(2)
    with e1:
        st.markdown("**Exportar**")
        if files.empty:
            st.info("Aún no hay velas descargadas.")
        else:
            pick = st.multiselect("Archivos", files["archivo"].tolist(), key="exp_pick",
                                  format_func=lambda n: (lambda r: f"{r.moneda} · {r.velas} · {r.mercado} · {r.MB} MB")(
                                      files.set_index("archivo").loc[n]))
            if pick:
                total = files.set_index("archivo").loc[pick, "MB"].sum()
                st.caption(f"{total:.0f} MB sin comprimir (el ZIP pesa bastante menos).")
                if st.button("Preparar ZIP", key="exp_go"):
                    st.session_state["exp_zip"] = pu.export_candles(pick)
            if st.session_state.get("exp_zip"):
                st.download_button("Descargar velas.zip", data=st.session_state["exp_zip"], file_name="velas.zip",
                                   mime="application/zip", key="exp_dl", icon=":material/download:")
    with e2:
        st.markdown("**Importar**")
        up = st.file_uploader("ZIP de velas exportado por otro bot", type=["zip"], key="imp_up")
        if up is not None and st.button("Agregar estas velas", key="imp_go"):
            try:
                for line in pu.import_candles(up.getvalue()):
                    (st.success if line.startswith("✔") else st.warning)(line)
            except Exception as e:  # noqa: BLE001
                st.error(f"No es un ZIP válido: {e}")


# --------------------------------------------------------------------------- conexión (API keys)
with tab_conn:
    st.write("Conecta **tu** cuenta de Binance para que el bot pueda operar. Las claves se guardan **solo en este "
             "PC** (archivo `.env` de la carpeta del bot) y el panel nunca las vuelve a mostrar. No se las pases a "
             "nadie, tampoco a quien te pasó el bot.")
    env = pu.env_status()
    st.markdown("**Estado**")
    ok = lambda b: "✓ configuradas" if b else "sin configurar"
    st.dataframe(pd.DataFrame([
        {"Cuenta": pu.KEY_KINDS["LIVE"], "Claves": ok(env["live_keys"]),
         "Uso": "Bots en modo live (dinero real)"},
        {"Cuenta": pu.KEY_KINDS["DEMO"], "Claves": ok(env["demo_keys"]),
         "Uso": "Bots de futuros en modo testnet (dinero ficticio)"},
        {"Cuenta": pu.KEY_KINDS["TESTNET"], "Claves": ok(env["testnet_keys"]),
         "Uso": "Bots de spot en modo testnet (dinero ficticio)"},
    ]), hide_index=True, width="stretch")

    with st.expander("Cómo crear tu API key en Binance (paso a paso)", icon=":material/key:", expanded=not env["live_keys"]):
        st.markdown(
            "1. Entra a **binance.com** → ícono de perfil → **Gestión de API** (API Management).\n"
            "2. **Crear API** → *Generada por el sistema* → ponle un nombre (p. ej. `bot`) y confirma con tu 2FA.\n"
            "3. Pulsa **Editar restricciones** y deja así:\n"
            "   - Activa **Habilitar lectura**\n"
            "   - Activa **Habilitar futuros** (si vas a usar futuros) y **Habilitar trading de spot y margen** (si usarás spot)\n"
            "   - **Nunca** actives *Habilitar retiros* (withdrawals): el bot no los necesita y es lo que protege tu dinero\n"
            "   - Recomendado: **Restringir el acceso solo a IP de confianza** y poner tu IP pública (botón de abajo). "
            "Si tu IP cambia, tendrás que actualizarla.\n"
            "4. Copia la **API Key** y la **Secret Key** (la Secret solo se ve una vez) y pégalas abajo.\n"
            "5. En Binance Futuros: **Preferencias → Modo de posición: One-way** (unidireccional).\n\n"
            "**Importante:** no tomes capturas de pantalla de esa página ni compartas las claves por chat. Si alguien las ve, "
            "borra esa API en Binance y crea otra.")
        if st.button("Ver mi IP pública", key="my_ip"):
            try:
                import urllib.request
                st.code(urllib.request.urlopen("https://api.ipify.org", timeout=10).read().decode(), language=None)
            except Exception as e:  # noqa: BLE001
                st.warning(f"No se pudo consultar ({e}). Búscala en Google como «cuál es mi IP».")

    st.markdown("**Guardar claves**")
    with st.form("keys_form", clear_on_submit=True):
        kind_label = st.radio("¿De qué cuenta son?", list(pu.KEY_KINDS.values()), horizontal=False)
        kind = {v: k for k, v in pu.KEY_KINDS.items()}[kind_label]
        k_in = st.text_input("API Key", type="password", placeholder="pega aquí la API Key")
        s_in = st.text_input("Secret Key", type="password", placeholder="pega aquí la Secret Key")
        no_withdraw = st.checkbox("Confirmo que esta API key **no** tiene activado «Habilitar retiros»")
        if st.form_submit_button("Guardar en este PC", type="primary", icon=":material/save:"):
            probs = pu.check_key_format(k_in.strip(), s_in.strip())
            if not no_withdraw:
                probs.append("Marca la casilla de que la key no tiene retiros activados (y revísalo en Binance).")
            if probs:
                for p_ in probs:
                    st.error(p_)
            else:
                pu.save_keys(kind, k_in, s_in)
                st.success(f"Claves de «{kind_label}» guardadas. Pruébalas abajo con «Probar conexión». "
                           "Los bots que ya estén corriendo las usan al reiniciarlos.")

    st.markdown("**Probar conexión** (no abre operaciones)")
    t1, t2, t3 = st.columns([2, 1, 1])
    t_sym = t1.text_input("Moneda", "BTC/USDT", key="conn_sym").strip().upper()
    t_mk = t2.radio("Mercado", ["futures", "spot"], horizontal=True, key="conn_mk")
    t_mode = t3.radio("Cuenta", ["live", "testnet"], horizontal=True, key="conn_mode",
                      help="live = Binance real · testnet = Demo Trading (futuros) o Spot Testnet")
    if st.button("Probar conexión", icon=":material/cable:", key="conn_test"):
        with st.spinner("Conectando con Binance..."):
            st.code(pu.run_check_cmd(t_sym, t_mk, t_mode), language=None)

    st.markdown("**Dinero real**")
    live_ok = st.toggle("Entiendo que en modo live el bot opera con mi dinero real y que puedo perderlo",
                        value=env["live_confirm"], key="live_confirm_tg",
                        help="Sin esto los bots en modo live no arrancan. Puedes desactivarlo cuando quieras.")
    if live_ok != env["live_confirm"]:
        pu.set_live_confirm(live_ok)
        st.toast("Modo live " + ("habilitado" if live_ok else "deshabilitado"))

    with st.expander("Borrar claves de este PC", icon=":material/delete:"):
        del_label = st.selectbox("Cuenta", list(pu.KEY_KINDS.values()), key="del_kind")
        if st.button("Borrar esas claves", key="del_keys"):
            pu.delete_keys({v: k for k, v in pu.KEY_KINDS.items()}[del_label])
            st.success("Borradas de este PC. Para anularlas del todo, bórralas también en Binance → Gestión de API.")

    # ----------------------------------------------------------------------- actualizaciones
    st.divider()
    st.subheader("Actualizaciones")
    st.caption("Descarga la última versión del bot desde GitHub. Conserva tus claves, tu configuración, las velas, "
               "los modelos entrenados y el historial de los bots; antes guarda una copia del código en backups.")
    if st.button("Buscar actualización", icon=":material/sync:", key="upd_check"):
        cached_update_check.clear()
        st.session_state["upd_info"] = pu.check_update()
    info = st.session_state.get("upd_info")
    if info:
        if info.get("error"):
            st.warning(info["error"])
        elif info["newer"]:
            fecha = f" ({pd.Timestamp(info['date']).tz_convert('America/Bogota'):%d/%m/%Y})" if info.get("date") else ""
            st.success(f"Hay una versión nueva: **{info['remote']}**{fecha} · tienes la {info['local']}.")
            if info.get("message"):
                st.markdown("**Qué trae**")
                st.text(info["message"])
            busy = pu.running_tags()
            if busy:
                st.info("Detén primero los bots (pestaña Bots): " + ", ".join(busy))
            if st.button("Actualizar ahora", type="primary", icon=":material/download:", key="upd_go",
                         disabled=bool(busy)):
                with st.spinner("Descargando e instalando... (1-3 minutos)"):
                    code, out = pu.run_update_cmd()
                st.code(out[-6000:], language=None)
                if code == 0:
                    cached_update_check.clear()
                    st.session_state.pop("upd_info", None)
                    st.success("Actualizado. Cierra esta ventana del panel y vuelve a abrir «2 Abrir el bot» para "
                               "usar la versión nueva; luego inicia tus bots otra vez.")
                else:
                    st.error("No se actualizó: arriba está el motivo. Tu instalación quedó como estaba.")
        else:
            st.info(f"Ya tienes la última versión ({info['local']}).")
    with st.expander("Clave de actualización (solo si el repositorio es privado)", icon=":material/key:"):
        st.caption("Si el repositorio de GitHub es privado, quien te pasó el bot te da una clave de solo lectura "
                   "(empieza por github_pat_). Se guarda solo en este PC y no se vuelve a mostrar.")
        st.markdown("Estado: " + ("**guardada**" if pu.has_update_token() else "sin clave"))
        with st.form("upd_token_form", clear_on_submit=True):
            tok = st.text_input("Clave de actualización", type="password", placeholder="github_pat_...")
            if st.form_submit_button("Guardar clave", icon=":material/save:"):
                t = tok.strip()
                if not t or any(c.isspace() for c in t):
                    st.error("Pega la clave completa, sin espacios.")
                else:
                    pu.save_update_token(t)
                    cached_update_check.clear()
                    st.success("Clave guardada. Pulsa «Buscar actualización».")
