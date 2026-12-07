"""Gestión de riesgo compartida por el backtest y la ejecución en vivo."""
from __future__ import annotations

from dataclasses import dataclass


@dataclass
class RiskManager:
    risk_per_trade: float
    max_position_pct: float
    max_daily_loss_pct: float
    max_drawdown_pct: float
    min_notional: float
    min_order_bump: bool = False        # cuenta pequeña: subir al mínimo del exchange si el riesgo lo permite
    max_risk_if_bumped: float = 0.03    # ...pero sin arriesgar más que esto del capital

    @classmethod
    def from_config(cls, cfg: dict) -> "RiskManager":
        return cls(**cfg["risk"])

    def position_size(self, equity: float, price: float, stop_price: float, leverage: float = 1.0,
                      min_order: float = 0.0) -> float:
        """Cantidad (en la moneda base) para largos o cortos.

        Se dimensiona para que, si salta el stop, la pérdida sea ~risk_per_trade del capital.
        El margen usado (valor de la posición / apalancamiento) no pasa de max_position_pct del capital.
        Ojo: el apalancamiento NO aumenta la pérdida si salta el stop; solo permite posiciones más
        grandes que el capital cuando el stop está cerca.

        Cuenta pequeña: si la orden queda por debajo del mínimo (min_notional o el del exchange),
        con min_order_bump se sube al mínimo solo si la pérdida al stop no supera max_risk_if_bumped.
        """
        per_unit_risk = abs(price - stop_price)
        if equity <= 0 or price <= 0 or per_unit_risk <= 0:
            return 0.0
        cap = equity * self.max_position_pct * leverage / price
        qty = min(equity * self.risk_per_trade / per_unit_risk, cap)
        floor = max(self.min_notional, min_order)
        if qty * price >= floor:
            return qty
        if not self.min_order_bump:
            return 0.0
        bumped = floor * 1.02 / price          # 2% extra para que el redondeo no lo deje bajo el mínimo
        if bumped > cap or bumped * per_unit_risk > equity * self.max_risk_if_bumped:
            return 0.0
        return bumped

    def can_open(self, equity: float, day_start_equity: float, peak_equity: float) -> tuple[bool, str]:
        if self.drawdown_breached(equity, peak_equity):
            return False, "kill switch: drawdown máximo alcanzado"
        if day_start_equity > 0 and equity < day_start_equity * (1 - self.max_daily_loss_pct):
            return False, "pérdida diaria máxima alcanzada"
        return True, "ok"

    def drawdown_breached(self, equity: float, peak_equity: float) -> bool:
        return peak_equity > 0 and equity < peak_equity * (1 - self.max_drawdown_pct)


def liquidation_price(entry: float, side: int, leverage: float, maintenance: float) -> float:
    """Precio de liquidación aproximado con margen aislado (sin contar comisiones)."""
    if leverage <= 1:
        return 0.0 if side == 1 else float("inf")
    return entry * (1 - side * (1 / leverage - maintenance))


def liquidation_safe(entry: float, stop: float, liq: float, buffer: float) -> bool:
    """La liquidación debe quedar al menos `buffer` veces más lejos que el stop."""
    if liq in (0.0, float("inf")):
        return True
    return abs(entry - liq) >= buffer * abs(entry - stop)
