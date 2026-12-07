"""Bucle de ejecución: revisa precio, stops y velas nuevas; decide y ejecuta órdenes.

Controles manuales (crear un archivo vacío en la carpeta del proyecto):
  STOP           -> detiene TODOS los bots sin tocar sus posiciones
  PANIC          -> TODOS los bots venden su posición y se detienen
  STOP_SOL-USDT  -> solo el bot de esa moneda (igual PANIC_SOL-USDT)

Convivencia con tu trading manual en la misma cuenta:
  - El bot solo usa su propio saldo (max_capital_quote) y solo vende lo que él compró.
  - Si vendes a mano monedas que el bot tenía, lo detecta y ajusta su posición.
  - Sus órdenes llevan clientOrderId "bot-..." para que las reconozcas en el historial.
"""
from __future__ import annotations

import json
import logging
import os
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

import ccxt
import pandas as pd

from .broker import Fill, PaperBroker, make_broker
import copy

from .config import (ROOT, base_timeframe, control_suffix, decision_label, decision_minutes, decision_seconds,
                     hourly, leverage, roll_n, sub_interval, tf_minutes)
from .features import atr
from .features import bar_slot, rolling_bars, stop_vol
from .model import load_bundle, predict_last
from .risk import RiskManager, liquidation_price, liquidation_safe
from .strategy import LONG, SHORT, Position, barrier_hit, barriers, decide

log = logging.getLogger("bot")


@dataclass
class State:
    mode: str = ""
    cash: float | None = None          # USDT asignados al bot (no toca el resto de tu saldo)
    capital: float | None = None       # tope con el que se inició (--capital); si cambia, se ajusta cash
    position: dict = field(default_factory=lambda: asdict(Position()))
    last_bar: str | None = None
    peak_equity: float = 0.0
    day: str | None = None
    day_start_equity: float = 0.0
    halted: bool = False
    paper_balances: dict | None = None
    trades: list = field(default_factory=list)
    pid: int | None = None             # proceso que corre el bot (lo usa el panel)
    heartbeat: str | None = None       # última vez que el bot guardó estado
    status: str = ""                   # "corriendo" / "detenido" / motivo de parada
    niveles: dict | None = None        # stop/take/ganancia si entrara AHORA en cada lado (lo muestra el panel)

    @classmethod
    def load(cls, path: str) -> "State":
        p = Path(path)
        if p.exists():
            return cls(**json.loads(p.read_text(encoding="utf-8")))
        return cls()

    def save(self, path: str, tries: int = 20, wait: float = 0.25) -> bool:
        """Guarda de forma atómica. En Windows el reemplazo falla ("Acceso denegado") si otro programa
        tiene el archivo abierto en ese instante (el panel leyéndolo, el antivirus): se reintenta."""
        tmp = Path(path).with_suffix(".tmp")
        data = json.dumps(asdict(self), indent=2, default=str)
        for i in range(tries):
            try:
                tmp.write_text(data, encoding="utf-8")
                tmp.replace(path)
                return True
            except PermissionError:
                time.sleep(wait)
        log.warning("No se pudo guardar %s (otro programa lo tiene abierto); se reintenta en el próximo ciclo.",
                    path)
        return False

    @property
    def pos(self) -> Position:
        return Position(**self.position)

    @pos.setter
    def pos(self, p: Position) -> None:
        self.position = asdict(p)


class Bot:
    def __init__(self, cfg: dict, mode: str, auto: bool = False, ignore_gate: bool = False):
        self.cfg, self.mode, self.auto = cfg, mode, auto
        self.ignore_gate = ignore_gate and mode != "live"
        self.live_cfg = cfg["live"]
        self.risk = RiskManager.from_config(cfg)
        self.bundle = load_bundle(cfg["paths"]["model_path"])
        self._check_model()
        self.tag = (cfg["symbol"].replace("/", "-") + ("-FUT" if cfg.get("market") == "futures" else "")
                    + control_suffix(decision_seconds(cfg)))
        self.hourly = hourly(cfg)                 # decide más seguido que el cierre de la vela
        self.dm, self.n = decision_minutes(cfg), roll_n(cfg)
        self.dsec = decision_seconds(cfg)         # cada cuánto decide (puede ser menos que las velas base)
        self.sub = sub_interval(cfg)              # p. ej. cada 15 s: vela "hasta ahora" con velas de 1m
        self._last_decision = 0.0
        self._lv_cache = None                     # (ATR, probabilidades, vela) de la última decisión
        self._hist = None                         # velas base en memoria (no se bajan 28.800 cada 5 min)
        # reglas de decisión: en modo horario la duración máxima se cuenta en horas (24 velas de 4h = 96 h)
        self.dcfg = copy.deepcopy(cfg)
        if self.hourly:
            self.dcfg["strategy"]["max_hold_bars"] = cfg["strategy"]["max_hold_bars"] * self.n
        self.futures = cfg.get("market") == "futures"
        self.lev = leverage(cfg)
        self.broker = make_broker(cfg, mode)
        if self.futures:
            self.broker.setup(self.lev)
        # stops en el exchange: solo futuros reales (en dry-run los vigila el bot)
        self.exchange_stops = (self.futures and cfg["futures"].get("exchange_stops", True)
                               and not isinstance(self.broker, PaperBroker))
        self.state_path = cfg["paths"]["state_path"]
        self.state = State.load(self.state_path)
        if self.state.mode and self.state.mode != mode:
            raise SystemExit(f"El estado guardado es de modo '{self.state.mode}'. "
                             f"Borra {self.state_path} para empezar de cero en '{mode}'.")
        self.state.mode = mode
        self._init_capital()

    # ---------- arranque ----------
    def _check_model(self):
        b = self.bundle
        if (b["symbol"] != self.cfg["symbol"] or b["timeframe"] != self.cfg["timeframe"]
                or b.get("market", "spot") != self.cfg.get("market", "spot")
                or bool(b.get("hourly")) != hourly(self.cfg)
                or (b.get("decision_minutes", 60 if b.get("hourly") else 0)) != decision_minutes(self.cfg)
                or b.get("decision_seconds", b.get("decision_minutes", 60 if b.get("hourly") else 0) * 60)
                != decision_seconds(self.cfg)):
            raise SystemExit("El modelo se entrenó con otro símbolo/timeframe/mercado. Reentrena.")
        age = pd.Timestamp.now(tz="UTC") - pd.Timestamp(b["trained_until"])
        if age.days > self.live_cfg["model_max_age_days"] and not self.auto:
            log.warning("El modelo tiene %d días. Considera reentrenar (python main.py train).", age.days)
        if "gate" not in b:
            log.warning("El modelo no tiene filtro de calidad (entrénalo con 'train' o 'auto').")
        elif not b["gate"]["passed"]:
            log.warning("El modelo NO pasó el filtro de calidad: modo observación (no abrirá posiciones)%s.",
                        " — ignorado por --ignore-gate" if self.ignore_gate else "")
        if b.get("gate", {}).get("explicacion"):
            from .explain import as_text
            log.info("Resultado del modelo en palabras:\n%s", as_text(b["gate"]["explicacion"]))

    @property
    def can_trade(self) -> bool:
        if self.ignore_gate:
            return True
        gate = self.bundle.get("gate")
        return bool(gate and gate["passed"])

    def side_enabled(self, side: int) -> bool:
        if side == LONG:
            return True
        if not self.futures or not self.cfg["futures"].get("allow_short"):
            return False
        gate = self.bundle.get("gate") or {}
        return self.ignore_gate or "short" in gate.get("sides", [])

    def equity(self, price: float) -> float:
        pos = self.state.pos
        if self.futures:
            return self.state.cash + pos.upnl(price)
        return self.state.cash + pos.qty * price

    def _maybe_retrain(self):
        if not self.auto:
            return
        trained = pd.Timestamp(self.bundle["trained_at"])
        due = pd.Timedelta(hours=self.cfg["auto"]["retrain_every_hours"])
        if pd.Timestamp.now(tz="UTC") - trained < due:
            return
        log.info("Reentrenando %s (modelo de %s)...", self.cfg["symbol"], trained)
        from .auto import learn
        before = self.can_trade
        try:
            self.bundle = learn(self.cfg)
        except (Exception, SystemExit) as e:  # nunca tumbar el bot por un reentrenamiento fallido
            log.error("Falló el reentrenamiento, se sigue con el modelo anterior: %s", e)
            self.bundle["trained_at"] = pd.Timestamp.now(tz="UTC").isoformat()  # reintenta en otro ciclo
            return
        if before != self.can_trade:
            log.warning("Estado del filtro de calidad cambió: %s",
                        "APROBADO → el bot puede abrir posiciones" if self.can_trade
                        else "NO APROBADO → modo observación")

    def _init_capital(self):
        s = self.state
        if isinstance(self.broker, PaperBroker) and s.paper_balances:
            self.broker.balances = s.paper_balances
        if s.cash is None:
            available = self.broker.quote_free()
            s.cash = min(available, float(self.live_cfg["max_capital_quote"])) \
                if self.mode != "dry-run" else available
            s.peak_equity = s.cash
            s.capital = float(self.live_cfg["max_capital_quote"])
            log.info("Capital asignado al bot: %.2f %s", s.cash, self.broker.quote)
        elif self.mode != "dry-run":
            self._resize_capital(float(self.live_cfg["max_capital_quote"]))
        if s.halted:
            raise SystemExit("El bot quedó detenido por el kill switch. Revisa los logs; "
                             f"para reanudar pon \"halted\": false en {self.state_path}.")

    def _resize_capital(self, cap: float):
        """Si reinicias el bot con otro capital, suma (o resta) la diferencia y conserva las ganancias."""
        s = self.state
        old = s.capital if s.capital is not None else s.cash
        if abs(cap - old) < 1e-9:
            s.capital = cap
            return
        if Position(**s.position).open:
            log.warning("Pediste capital %.2f (antes %.2f), pero el bot tiene una posición abierta: el cambio "
                        "se aplicará cuando lo reinicies sin posición.", cap, old)
            return
        new = max(0.0, s.cash + cap - old)
        available = self.broker.quote_free()
        if new > available:
            log.warning("Solo hay %.2f %s libres en la cuenta: el bot usará eso en vez de %.2f.",
                        available, self.broker.quote, new)
            new = available
        delta = new - s.cash
        s.peak_equity = max(s.peak_equity + delta, new)
        s.day_start_equity = s.day_start_equity + delta if s.day_start_equity else new
        log.info("Capital del bot cambiado: %.2f → %.2f %s (tope %.2f → %.2f)", s.cash, new,
                 self.broker.quote, old, cap)
        s.cash, s.capital = new, cap

    # ---------- órdenes ----------
    def _open(self, side: int, qty: float, atr_value: float, reason: str):
        if self.futures:
            self._open_futures(side, qty, atr_value, reason)
        else:
            self._buy(qty, atr_value, reason)

    def _close(self, reason: str):
        if self.futures:
            self._close_futures(reason)
        else:
            self._sell(reason)

    def _record(self, pos: Position, exit_price: float, pnl, reason: str):
        self.state.trades.append({"t": pd.Timestamp.now(tz="UTC").isoformat(), "lado": pos.name,
                                  "entrada": pos.entry, "salida": exit_price, "qty": pos.qty,
                                  "pnl": pnl, "motivo": reason})

    def _open_futures(self, side: int, qty: float, atr_value: float, reason: str):
        try:
            fill = self.broker.open_position(side, qty)
        except Exception as e:
            fill = self._adopt_after_error(side, e)
        self.state.cash -= fill.fee_quote
        stop, take = barriers(fill.average, atr_value, self.cfg, side)
        liq = liquidation_price(fill.average, side, self.lev, self.cfg["futures"]["maintenance_margin"])
        pos = Position(qty=fill.filled, entry=fill.average, stop=stop, take=take, side=side,
                       leverage=self.lev, liq=liq)
        self.state.pos = pos
        log.info("ABRE %s %.6f %s @ %.4f | %gx | stop %.4f | take %.4f | liq ~%.4f | %s",
                 pos.name, fill.filled, self.broker.base, fill.average, self.lev, stop, take, liq, reason)
        if self.exchange_stops:
            try:
                pos.stop_id, pos.take_id = self.broker.place_protection(pos)
                self.state.pos = pos
                log.info("Stop y take colocados en el exchange.")
            except Exception as e:  # nunca dejar una posición apalancada sin stop
                log.error("No se pudo colocar el stop en el exchange (%s): se cierra la posición.", e)
                self._close_futures("sin_stop")

    def _adopt_after_error(self, side: int, err: Exception) -> Fill:
        """La orden dio error (p. ej. se cortó internet justo al enviarla). Si Binance SÍ abrió la posición,
        el bot la adopta para ponerle stop y take; si no se abrió, el error sigue (no pasa nada)."""
        if not self.exchange_stops:
            raise err
        time.sleep(2)
        try:
            n = self.broker.position_contracts() or 0.0
        except Exception:
            raise err
        if n * side <= 0:
            raise err
        entry = self.broker.position_entry() or self.broker.last_price()
        log.error("La orden respondió con error (%s), pero la posición SÍ se abrió en Binance: el bot la toma "
                  "y le pone stop y take.", err)
        return Fill(abs(n), entry, fee_quote=abs(n) * entry * self.broker.fee)

    def _ensure_protection(self):
        """Posición del bot sin stop en el exchange (falló al ponerlo): se reintenta; si no se puede, se cierra."""
        pos = self.state.pos
        if not (self.exchange_stops and pos.open and pos.stop_id is None):
            return
        try:
            pos.stop_id, pos.take_id = self.broker.place_protection(pos)
            self.state.pos = pos
            log.warning("Stop y take colocados en el exchange (reintento).")
        except Exception as e:
            log.error("Sigue sin poderse poner el stop (%s): se cierra la posición.", e)
            self._close_futures("sin_stop")

    def _close_futures(self, reason: str):
        pos = self.state.pos
        if self.exchange_stops:
            self.broker.cancel_protection(pos)
        fill = self.broker.close_position(pos)
        pnl = pos.side * fill.filled * (fill.average - pos.entry) - fill.fee_quote
        self.state.cash += pnl
        self._record(pos, fill.average, pnl, reason)
        self.state.pos = Position()
        log.info("CIERRA %s %.6f %s @ %.4f | PnL %.2f %s | %s",
                 pos.name, fill.filled, self.broker.base, fill.average, pnl, self.broker.quote, reason)

    def _buy(self, qty: float, atr_value: float, reason: str):
        fill = self.broker.market_buy(qty)
        cost = fill.filled * fill.average + fill.fee_quote
        stop, take = barriers(fill.average, atr_value, self.cfg)
        self.state.cash -= cost
        self.state.pos = Position(qty=fill.filled - fill.fee_base, entry=fill.average, stop=stop, take=take)
        log.info("COMPRA %.6f %s @ %.2f | stop %.2f | take %.2f | %s",
                 fill.filled, self.broker.base, fill.average, stop, take, reason)

    def _sell(self, reason: str):
        pos = self.state.pos
        fill = self.broker.market_sell(pos.qty)
        proceeds = fill.filled * fill.average - fill.fee_quote
        self.state.cash += proceeds
        pnl = proceeds - pos.qty * pos.entry
        self._record(pos, fill.average, pnl, reason)
        self.state.pos = Position()
        log.info("VENTA %.6f %s @ %.2f | PnL %.2f %s | %s",
                 fill.filled, self.broker.base, fill.average, pnl, self.broker.quote, reason)

    # ---------- un ciclo ----------
    def _reconcile(self, price: float):
        """Si vendiste a mano monedas que el bot tenía, ajusta su posición."""
        if self.futures:
            return self._reconcile_futures(price)
        pos = self.state.pos
        if not pos.open:
            return
        held = self.broker.base_total()
        if held >= pos.qty * 0.995:
            return
        if held * price < self.risk.min_notional:
            log.warning("La posición del bot (%.6f %s) ya no está en la cuenta: se vendió fuera del bot. "
                        "Se da por cerrada.", pos.qty, self.broker.base)
            self.state.trades.append({"t": pd.Timestamp.now(tz="UTC").isoformat(), "entrada": pos.entry,
                                      "salida": price, "qty": pos.qty, "pnl": None, "motivo": "externa"})
            self.state.cash += held * price  # lo poco que quede se considera del bot
            self.state.pos = Position()
        else:
            log.warning("Solo quedan %.6f de %.6f %s del bot (venta manual?). Se ajusta la posición.",
                        held, pos.qty, self.broker.base)
            pos.qty = held
            self.state.pos = pos

    def _reconcile_futures(self, price: float):
        """Compara la posición del bot con la del exchange (stop/take ejecutado, liquidación, cierre manual)."""
        pos = self.state.pos
        if not pos.open:
            return
        n = self.broker.position_contracts()
        if n is None:  # dry-run
            return
        held = n * pos.side  # positivo si el exchange tiene posición en el mismo sentido
        if held >= pos.qty * 0.995:
            return
        if held <= 0 or abs(held) * price < self.risk.min_notional:
            fee = self.cfg["futures"]["fee"]
            if pos.side * (price - pos.liq) <= 0:
                reason, exit_px = "liquidacion", pos.liq
                pnl = -pos.qty * pos.entry / pos.leverage
            else:
                near_stop = abs(price - pos.stop) <= abs(price - pos.take)
                reason = ("stop (exchange)" if near_stop else "take (exchange)") if self.exchange_stops \
                    else "cierre externo"
                exit_px = (pos.stop if near_stop else pos.take) if self.exchange_stops else price
                pnl = pos.upnl(exit_px) - pos.qty * exit_px * fee
            log.warning("La posición %s ya no está abierta en el exchange: %s. PnL estimado %.2f %s.",
                        pos.name, reason, pnl, self.broker.quote)
            self.broker.cancel_protection(pos)   # cancela la orden de protección que sobró
            self.state.cash += pnl
            self._record(pos, exit_px, pnl, reason + " (estimado)")
            self.state.pos = Position()
        else:
            log.warning("El exchange tiene %.6f y el bot esperaba %.6f %s (¿cierre parcial manual?). "
                        "Se ajusta la posición.", held, pos.qty, self.broker.base)
            pos.qty = held
            self.state.pos = pos

    def step(self):
        price = self.broker.last_price()
        self._reconcile(price)
        self._ensure_protection()
        s, pos = self.state, self.state.pos

        # 1) stop / take locales (se revisan en cada ciclo; en futuros reales son el respaldo
        #    de las órdenes que ya están en el exchange)
        hit = barrier_hit(pos, price, price)
        if hit:
            self._close(hit)

        # 2) contabilidad de riesgo
        pos = s.pos
        equity = self.equity(price)
        today = pd.Timestamp.now(tz="UTC").date().isoformat()
        if s.day != today:
            s.day, s.day_start_equity = today, equity
        s.peak_equity = max(s.peak_equity, equity)
        if self._lv_cache:   # niveles "si entrara ahora" con el precio de este instante (cada ciclo)
            s.niveles = self._levels(price, equity)
        if self.risk.drawdown_breached(equity, s.peak_equity):
            log.error("KILL SWITCH: equity %.2f < %.0f%% del máximo %.2f",
                      equity, (1 - self.risk.max_drawdown_pct) * 100, s.peak_equity)
            if pos.open:
                self._close("kill_switch")
            s.halted = True
            return

        # 3) ¿vela nueva cerrada?
        new_bar = True
        if self.hourly:
            tf, btf = pd.Timedelta(minutes=self.dm), base_timeframe(self.cfg)
            probe = self.broker.fetch_ohlcv(limit=3, timeframe=btf)   # consulta liviana cada ciclo
            new_bar = not probe.empty and s.last_bar != probe.index[-1].isoformat()
            due = self.sub and time.monotonic() - self._last_decision >= self.dsec
            if not new_bar and not due:
                return
            # historia de 600 velas de la estrategia (indicadores largos y GARCH estables)
            df = self._history(btf, 600 * self.n)
        else:
            df = self.broker.fetch_ohlcv(limit=500)
            tf = pd.Timedelta(milliseconds=self.broker.tf_ms)
        last_ts = df.index[-1]
        if s.last_bar == last_ts.isoformat():
            new_bar = False
            if not self.sub:
                return
        if new_bar:
            prev = pd.Timestamp(s.last_bar) if s.last_bar else None
            s.last_bar = last_ts.isoformat()
            self._maybe_retrain()
            if pos.open and prev is not None:
                pos.bars_held += max(1, int((last_ts - prev) / tf))
                s.pos = pos
            age = pd.Timestamp.now(tz="UTC") - (last_ts + tf)
            if not self.sub and age > tf * self.live_cfg.get("max_signal_delay", 0.5):
                log.info("Vela %s cerró hace %s; se espera la siguiente para operar.", last_ts, age)
                return

        if self.sub:   # decide con la vela que termina AHORA (velas de 1m + la que está en curso)
            self._last_decision = time.monotonic()
            bars = self._now_bars(df)
            probs = predict_last(self.bundle, bars, bars_ready=True)
        else:
            bars = None
            probs = predict_last(self.bundle, df)
        if not self.side_enabled(SHORT):
            probs["short"] = None
        action = decide(probs, pos, self.dcfg)
        p_txt = f"P(largo) {probs['long']:.3f}" + (f" | P(corto) {probs['short']:.3f}" if probs["short"] is not None else "")
        if bars is None:
            bars = (rolling_bars(df, self.n, int(bar_slot(df.index[-1:], self.n, self.dm)[0]),
                                 base_minutes=self.dm) if self.hourly else df)
        self._lv_cache = (float(stop_vol(bars, self.cfg).iloc[-1]), dict(probs), bars.index[-1].isoformat())
        s.niveles = self._levels(price, equity)
        if new_bar or action != "hold":   # con decisiones cada pocos segundos solo se anota lo importante
            log.info("%s %s | close %.4f | %s | equity %.2f | acción %s",
                     "Vela" if not self.sub else "Ahora", bars.index[-1],
                     bars["close"].iloc[-1], p_txt, equity, action)
            self._save_levels(s.niveles)   # va a logs/<bot>_niveles.csv y al panel, no a esta ventana

        if action == "exit":
            own = probs["long"] if pos.side == LONG else probs["short"]
            self._close("señal" if own is not None and own < self.cfg["strategy"]["exit_threshold"] else "tiempo")
        elif action in ("enter_long", "enter_short"):
            side = LONG if action == "enter_long" else SHORT
            if not self.can_trade:
                log.info("Señal ignorada: modelo en observación (no pasó el filtro de calidad).")
                return
            ok, why = self.risk.can_open(equity, s.day_start_equity, s.peak_equity)
            if not ok:
                log.info("No se abre posición: %s", why)
                return
            if self.futures and not isinstance(self.broker, PaperBroker):
                foreign = self.broker.position_contracts()
                if foreign:
                    log.warning("Hay una posición de %.6f %s en futuros que NO es del bot (¿manual?). En futuros "
                                "las posiciones de una moneda se suman, así que el bot no abre nada en esta "
                                "moneda mientras exista.", foreign, self.broker.base)
                    return
            a = self._lv_cache[0]   # ATR (o ATR×GARCH) de la vela de la estrategia, ya calculado  # ATR (o ATR×GARCH); en modo horario, de la vela de 4h
            stop, _ = barriers(price, a, self.cfg, side)
            if self.futures:
                liq = liquidation_price(price, side, self.lev, self.cfg["futures"]["maintenance_margin"])
                if not liquidation_safe(price, stop, liq, self.cfg["futures"]["liq_buffer"]):
                    log.info("Operación descartada: la liquidación (~%.4f) queda demasiado cerca del stop (%.4f).",
                             liq, stop)
                    return
            min_cost = self.broker.min_cost(price) if hasattr(self.broker, "min_cost") else 0.0
            qty = self.risk.position_size(equity, price, stop, self.lev, min_order=min_cost)
            free = self.broker.quote_free()
            if free < s.cash:
                log.warning("Saldo libre %.2f %s < capital del bot %.2f: lo estás usando a mano. "
                            "El bot solo usará lo disponible.", free, self.broker.quote, s.cash)
            budget = min(s.cash, free)
            costs = self.broker.fee + self.cfg["costs"]["slippage"]
            if self.futures:   # el margen (valor / apalancamiento) debe caber en el presupuesto
                qty = min(qty, budget * 0.95 * self.lev / (price * (1 + costs * self.lev)))
            else:
                qty = min(qty, budget / (price * (1 + costs)))
            if qty * price < max(self.risk.min_notional, min_cost):
                log.info("No se opera: la orden (%.2f %s) no llega al mínimo (%.2f) sin arriesgar más de "
                         "%.0f%% del capital, o no alcanza el saldo.", qty * price, self.broker.quote,
                         max(self.risk.min_notional, min_cost), self.risk.max_risk_if_bumped * 100)
                return
            p_own = probs["long"] if side == LONG else probs["short"]
            self._open(side, qty, a, f"P={p_own:.3f}")

    def _levels(self, price: float, equity: float) -> dict:
        """Stop, take, tamaño y ganancia/pérdida si el bot entrara AHORA en cada lado, con sus reglas
        (ATR de la vela de la estrategia, riesgo por operación, orden mínima, liquidación). Informativo:
        el bot solo entra si la probabilidad de ese lado llega al umbral."""
        a, probs, bar = self._lv_cache
        th = self.cfg["strategy"]["enter_threshold"]
        out = {"hora": pd.Timestamp.now(tz="UTC").isoformat(timespec="seconds"), "vela": bar, "precio": price,
               "atr": a, "umbral": th, "apalancamiento": self.lev if self.futures else 1}
        min_cost = self.broker.min_cost(price) if hasattr(self.broker, "min_cost") else 0.0
        minimum = max(self.risk.min_notional, min_cost)
        costs = self.broker.fee + self.cfg["costs"]["slippage"]
        budget = min(self.state.cash or equity, equity)
        for side, name, key in ((LONG, "largo", "long"), (SHORT, "corto", "short")):
            if side == SHORT and not self.futures:
                continue
            stop, take = barriers(price, a, self.cfg, side)
            p = probs.get(key)
            d = {"p": p, "stop": stop, "take": take, "stop_pct": (stop / price - 1) * 100,
                 "take_pct": (take / price - 1) * 100, "nota": ""}
            notes = []
            if p is None:
                notes.append("cortos deshabilitados")
            elif p < th:
                notes.append(f"P {p:.3f} < {th:.2f}: el bot no entraría")
            else:
                notes.append("señal: el bot entraría")
            if self.futures:
                liq = liquidation_price(price, side, self.lev, self.cfg["futures"]["maintenance_margin"])
                d["liq"] = liq
                if not liquidation_safe(price, stop, liq, self.cfg["futures"]["liq_buffer"]):
                    notes.append("liquidación muy cerca del stop")
            qty = self.risk.position_size(equity, price, stop, self.lev, min_order=min_cost)
            qty = min(qty, budget * 0.95 * self.lev / (price * (1 + costs * self.lev)) if self.futures
                      else budget / (price * (1 + costs)))
            if qty * price < minimum:
                notes.append(f"la orden mínima ({minimum:.2f}) arriesgaría más de "
                             f"{self.risk.max_risk_if_bumped * 100:.0f}% o no alcanza el saldo")
                qty = minimum * 1.02 / price
            notional = qty * price
            fees = notional * costs * 2
            gana, pierde = qty * abs(take - price) - fees, qty * abs(price - stop) + fees
            d.update(qty=qty, valor=notional, margen=notional / (self.lev if self.futures else 1),
                     gana=gana, pierde=pierde,                         # ganancia máxima (take) / pérdida máxima (stop)
                     gana_pct=gana / equity * 100 if equity else 0.0,  # % de tu capital
                     pierde_pct=pierde / equity * 100 if equity else 0.0,
                     nota="; ".join(notes))
            out[name] = d
        return out

    def _save_levels(self, lv: dict) -> None:
        """Historial de 'si entrara ahora' (una fila por decisión anotada) en logs/<bot>_niveles.csv."""
        try:
            from .config import symbol_tag
            path = ROOT / "logs" / f"{symbol_tag(self.cfg)}_niveles.csv"
            row = {"hora": lv["hora"], "precio": lv["precio"], "atr": lv["atr"]}
            for name in ("largo", "corto"):
                d = lv.get(name) or {}
                for k in ("p", "stop", "take", "valor", "gana", "pierde"):
                    row[f"{name}_{k}"] = d.get(k)
            new = not path.exists()
            with open(path, "a", encoding="utf-8") as fh:
                if new:
                    fh.write(",".join(row) + "\n")
                fh.write(",".join("" if v is None else f"{v:.8g}" if isinstance(v, float) else str(v)
                                  for v in row.values()) + "\n")
        except OSError as e:   # nunca frena al bot por esto
            log.debug("No se pudo guardar el historial de niveles: %s", e)

    @staticmethod
    def _levels_text(lv: dict) -> str:
        parts = [f"Si entrara ahora a {lv['precio']:.6g}:"]
        for name in ("largo", "corto"):
            d = lv.get(name)
            if not d:
                continue
            p = "—" if d["p"] is None else f"{d['p']:.3f}"
            parts.append(f"{name.upper()} (P {p}) stop {d['stop']:.6g} ({d['stop_pct']:+.1f}%) take {d['take']:.6g} "
                         f"({d['take_pct']:+.1f}%) · {d['valor']:.2f} USDT → ganancia máx +{d['gana']:.2f} "
                         f"({d['gana_pct']:+.1f}%) / pérdida máx -{d['pierde']:.2f} (-{d['pierde_pct']:.1f}%)")
        return " | ".join(parts)

    def _history(self, tf: str, need: int) -> pd.DataFrame:
        """Últimas `need` velas base. La primera vez las baja todas; después solo las que faltan."""
        h, step = self._hist, pd.Timedelta(minutes=self.dm)
        if h is not None and len(h) >= need * 0.9:
            missing = int((pd.Timestamp.now(tz="UTC") - h.index[-1]) / step) + 3
            if missing <= 1000:
                new = self.broker.fetch_ohlcv(limit=missing, timeframe=tf)
                if len(new) and new.index[0] <= h.index[-1] + step:   # empalma sin huecos
                    h = pd.concat([h, new])
                    self._hist = h[~h.index.duplicated(keep="last")].sort_index().iloc[-need:]
                    return self._hist
        self._hist = self.broker.fetch_ohlcv(limit=need, timeframe=tf)
        return self._hist

    def _now_bars(self, df: pd.DataFrame) -> pd.DataFrame:
        """Velas de la estrategia cuya última termina en este instante.

        Las anteriores salen de las velas base cerradas (con hasta una vela base de diferencia, p. ej. 5 min
        en velas de 4h); la última se arma con las velas de 1m de la ventana, incluida la que está en curso
        (su cierre es el precio actual).
        """
        T = tf_minutes(self.cfg["timeframe"])
        now = pd.Timestamp.now(tz="UTC")
        cur = now.floor(f"{self.dm}min")          # vela base en curso
        bars = rolling_bars(df, self.n, int(bar_slot(pd.DatetimeIndex([cur]), self.n, self.dm)[0]),
                            base_minutes=self.dm)
        fine = self.broker.fetch_ohlcv(limit=T + 2, timeframe="1m", include_open=True)
        w = fine[fine.index > now - pd.Timedelta(minutes=T)]
        if w.empty:
            return bars
        row = pd.DataFrame({"open": [w["open"].iloc[0]], "high": [w["high"].max()], "low": [w["low"].min()],
                            "close": [w["close"].iloc[-1]], "volume": [w["volume"].sum()]}, index=[w.index[-1]])
        return pd.concat([bars[bars.index < row.index[0]], row])

    # ---------- bucle ----------
    def _consume(self, name: str) -> bool:
        """True si existe el archivo de control global o el de esta moneda (este último se borra)."""
        own = ROOT / f"{name}_{self.tag}"
        if own.exists():
            own.unlink(missing_ok=True)
            return True
        return (ROOT / name).exists()

    def run(self):
        errors = 0
        self.state.pid, self.state.status = os.getpid(), "corriendo"
        log.info("Bot iniciado en modo %s sobre %s %s%s | capital %.2f %s | %s | "
                 "crea STOP_%s o PANIC_%s para detenerlo.",
                 self.mode, self.cfg["symbol"], self.cfg["timeframe"],
                 f" ({decision_label(self.dsec)})" if self.hourly else "", self.state.cash, self.broker.quote,
                 "OPERANDO" if self.can_trade else "OBSERVACIÓN", self.tag, self.tag)
        try:
            while True:
                if self._consume("PANIC"):
                    log.warning("Archivo PANIC encontrado: cerrando posición y deteniendo.")
                    if self.state.pos.open:
                        self._close("panic")
                    self.state.status = "detenido (PANIC)"
                    break
                if self._consume("STOP"):
                    log.warning("Archivo STOP encontrado: detenido (posición sin tocar).")
                    self.state.status = "detenido (STOP)"
                    break
                try:
                    self.step()
                    errors = 0
                except (ccxt.NetworkError, ccxt.RequestTimeout) as e:
                    errors += 1
                    log.warning("Error de red (%d seguidos): %s", errors, e)
                except ccxt.ExchangeError as e:
                    errors += 1
                    log.error("Error del exchange (%d seguidos): %s", errors, e)
                except (OSError, ValueError, KeyError) as e:   # p. ej. un archivo bloqueado un instante
                    errors += 1
                    log.exception("Error (%d seguidos), se reintenta en el próximo ciclo: %s", errors, e)
                finally:
                    self._persist()
                if self.state.halted:
                    self.state.status = "detenido (kill switch)"
                    break
                if errors >= self.live_cfg["max_consecutive_errors"]:
                    log.error("Demasiados errores seguidos; el bot se detiene.")
                    self.state.status = "detenido (errores)"
                    break
                # si decide cada 15 o 30 s, revisa con esa frecuencia (si no, cada poll_seconds)
                time.sleep(min(self.live_cfg["poll_seconds"], self.dsec) if self.sub else self.live_cfg["poll_seconds"])
        except KeyboardInterrupt:
            log.info("Detenido con Ctrl+C.")
            self.state.status = "detenido (Ctrl+C)"
        except Exception as e:
            log.exception("Error inesperado: %s", e)
            self.state.status = f"detenido (error: {e})"
            raise
        finally:
            if self.state.status == "corriendo":
                self.state.status = "detenido"
            self.state.pid = None
            self._persist()

    def _persist(self):
        self.state.heartbeat = pd.Timestamp.now(tz="UTC").isoformat()
        if isinstance(self.broker, PaperBroker):
            self.state.paper_balances = self.broker.balances
        self.state.save(self.state_path)
