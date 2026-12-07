"""Lógica de decisión, idéntica en backtest y en vivo."""
from __future__ import annotations

from dataclasses import dataclass

LONG, SHORT = 1, -1


@dataclass
class Position:
    qty: float = 0.0
    entry: float = 0.0
    stop: float = 0.0
    take: float = 0.0
    bars_held: int = 0
    side: int = LONG          # +1 largo, -1 corto
    leverage: float = 1.0
    liq: float = 0.0          # precio de liquidación estimado (solo futuros)
    stop_id: str | None = None   # órdenes de protección colocadas en el exchange
    take_id: str | None = None

    @property
    def open(self) -> bool:
        return self.qty > 0

    @property
    def name(self) -> str:
        return "LARGO" if self.side == LONG else "CORTO"

    def upnl(self, price: float) -> float:
        return self.side * self.qty * (price - self.entry)


def barrier_hit(pos: Position, low: float, high: float) -> str | None:
    """Revisa stop / take dentro de una vela. Si se tocan ambos, gana el stop (conservador)."""
    if not pos.open:
        return None
    if pos.side == LONG:
        if low <= pos.stop:
            return "stop"
        if high >= pos.take:
            return "take"
    else:
        if high >= pos.stop:
            return "stop"
        if low <= pos.take:
            return "take"
    return None


def decide(probs: dict, pos: Position, cfg: dict) -> str:
    """Devuelve 'enter_long', 'enter_short', 'exit' u 'hold' al cierre de una vela.

    probs = {"long": P(largo gane), "short": P(corto gane) o None si no hay modelo de cortos}.
    """
    s = cfg["strategy"]
    p_long, p_short = probs.get("long"), probs.get("short")
    if pos.open:
        p_own = p_long if pos.side == LONG else p_short
        if p_own is not None and p_own < s["exit_threshold"]:
            return "exit"
        if pos.bars_held >= s["max_hold_bars"]:
            return "exit"
        return "hold"
    want_long = p_long is not None and p_long >= s["enter_threshold"]
    want_short = p_short is not None and p_short >= s["enter_threshold"]
    if want_long and want_short:  # señales contradictorias: solo si una es claramente más fuerte
        if abs(p_long - p_short) < 0.05:
            return "hold"
        return "enter_long" if p_long > p_short else "enter_short"
    if want_long:
        return "enter_long"
    if want_short:
        return "enter_short"
    return "hold"


def barriers(price: float, atr_value: float, cfg: dict, side: int = LONG) -> tuple[float, float]:
    s = cfg["strategy"]
    return (price - side * s["atr_stop_mult"] * atr_value,
            price + side * s["atr_take_mult"] * atr_value)
