"""Acceso al exchange: simulado (dry-run), entorno de prueba (testnet/demo) o real (live).

Spot:     compra y vende la moneda.
Futuros:  abre largos o cortos con apalancamiento y margen aislado; el stop-loss y el
          take-profit quedan colocados en el exchange (órdenes condicionales reduceOnly),
          así protegen la posición aunque el PC se apague.
"""
from __future__ import annotations

import logging
import os
import time
from dataclasses import dataclass

import ccxt
import pandas as pd

from .config import MAX_LEVERAGE, fee as fee_for
from .data import drop_unclosed, ohlcv_to_df, public_exchange

log = logging.getLogger("bot")


@dataclass
class Fill:
    filled: float        # cantidad base ejecutada
    average: float       # precio medio
    fee_base: float = 0  # comisión cobrada en la moneda base (p. ej. BTC)
    fee_quote: float = 0 # comisión cobrada en la moneda cotizada (p. ej. USDT)


def _default_type(exchange: str, market: str) -> dict:
    if market != "futures":
        return {"defaultType": "spot"}
    return {"defaultType": "future" if exchange.startswith("binance") else "swap"}


class BaseBroker:
    def __init__(self, cfg: dict, exchange: ccxt.Exchange, data_exchange: ccxt.Exchange | None = None):
        self.cfg = cfg
        self.ex = exchange
        # Las velas para la señal salen siempre del mercado real (el mismo con el que se entrenó),
        # aunque las órdenes vayan al entorno de prueba.
        self.data_ex = data_exchange or exchange
        self.symbol = cfg.get("ccxt_symbol", cfg["symbol"])
        self.base, self.quote = cfg["symbol"].split("/")
        self.tf_ms = self.ex.parse_timeframe(cfg["timeframe"]) * 1000
        self.fee = fee_for(cfg)

    def fetch_ohlcv(self, limit: int = 500, timeframe: str | None = None, include_open: bool = False) -> pd.DataFrame:
        """Últimas `limit` velas cerradas (include_open: también la que está en curso).
        Si se piden más de 1000, se descargan por partes."""
        tf = timeframe or self.cfg["timeframe"]
        tf_ms = self.ex.parse_timeframe(tf) * 1000
        if limit <= 1000:
            rows = self.data_ex.fetch_ohlcv(self.symbol, tf, limit=limit)
        else:
            rows, since = [], int(pd.Timestamp.now(tz="UTC").timestamp() * 1000) - (limit + 1) * tf_ms
            for _ in range(limit // 1000 + 2):
                batch = self.data_ex.fetch_ohlcv(self.symbol, tf, since=since, limit=1000)
                if not batch or (rows and batch[-1][0] <= rows[-1][0]):
                    break
                rows.extend(batch)
                since = batch[-1][0] + tf_ms
                if len(batch) < 1000:
                    break
        df = ohlcv_to_df(rows)
        return df if include_open else drop_unclosed(df, tf_ms)

    def last_price(self) -> float:
        return float(self.ex.fetch_ticker(self.symbol)["last"])

    def _order_params(self, **extra) -> dict:
        # Etiqueta las órdenes del bot para distinguirlas de las tuyas en el historial
        return {"clientOrderId": f"bot-{self.base}{self.quote}-{int(time.time() * 1000)}", **extra}


# =============================================================================== simulado
class PaperBroker(BaseBroker):
    """Precios reales del exchange, órdenes simuladas. No necesita API key."""

    def __init__(self, cfg: dict, exchange: ccxt.Exchange | None = None):
        ex = exchange or public_exchange(cfg["exchange"], cfg.get("market", "spot"))
        super().__init__(cfg, ex)
        self.slip = cfg["costs"]["slippage"]
        self.balances = {self.quote: float(cfg["dry_run"]["starting_quote"]), self.base: 0.0}

    def quote_free(self) -> float:
        return self.balances[self.quote]

    def base_free(self) -> float:
        return self.balances[self.base]

    def base_total(self) -> float:
        return self.balances[self.base]

    # ---- spot
    def market_buy(self, qty: float) -> Fill:
        px = self.last_price() * (1 + self.slip)
        cost = qty * px
        fee = cost * self.fee
        if cost + fee > self.balances[self.quote] + 1e-9:
            raise ccxt.InsufficientFunds("saldo simulado insuficiente")
        self.balances[self.quote] -= cost + fee
        self.balances[self.base] += qty
        return Fill(qty, px, fee_quote=fee)

    def market_sell(self, qty: float) -> Fill:
        qty = min(qty, self.balances[self.base])
        px = self.last_price() * (1 - self.slip)
        fee = qty * px * self.fee
        self.balances[self.base] -= qty
        self.balances[self.quote] += qty * px - fee
        return Fill(qty, px, fee_quote=fee)

    # ---- futuros simulados (stop/take los vigila el bot en cada ciclo)
    def setup(self, leverage: float) -> None:
        pass

    def position_contracts(self) -> float | None:
        return None  # no hay cuenta real que reconciliar

    def open_position(self, side: int, qty: float) -> Fill:
        px = self.last_price() * (1 + side * self.slip)
        fee = qty * px * self.fee
        self.balances[self.quote] -= fee
        return Fill(qty, px, fee_quote=fee)

    def close_position(self, pos) -> Fill:
        px = self.last_price() * (1 - pos.side * self.slip)
        fee = pos.qty * px * self.fee
        self.balances[self.quote] += pos.side * pos.qty * (px - pos.entry) - fee
        return Fill(pos.qty, px, fee_quote=fee)

    def place_protection(self, pos) -> tuple[str | None, str | None]:
        return None, None

    def cancel_protection(self, pos) -> None:
        pass


# =============================================================================== exchange real
def apply_api_domain(exchange: ccxt.Exchange, cfg: dict) -> ccxt.Exchange:
    """Apunta las URLs de la API a otro dominio de Binance (p. ej. binance.bh). Solo para cuentas reales."""
    domain = (cfg.get("api_domain") or "binance.com").strip().lower()
    if not cfg["exchange"].startswith("binance") or domain == "binance.com":
        return exchange

    def swap(node):
        if isinstance(node, dict):
            return {k: swap(v) for k, v in node.items()}
        if isinstance(node, str):
            return node.replace("binance.com/", f"{domain}/")
        return node

    exchange.urls["api"] = swap(exchange.urls["api"])
    log.info("Usando el dominio de API %s", domain)
    return exchange


def _keys(prefix: str) -> dict:
    key, secret = os.getenv(f"{prefix}_API_KEY"), os.getenv(f"{prefix}_API_SECRET")
    if not key or not secret:
        raise SystemExit(f"Faltan {prefix}_API_KEY / {prefix}_API_SECRET en el archivo .env")
    params = {"apiKey": key, "secret": secret, "enableRateLimit": True}
    if os.getenv(f"{prefix}_API_PASSWORD"):
        params["password"] = os.getenv(f"{prefix}_API_PASSWORD")
    return params


class _ExchangeMixin:
    def _to_fill(self, order: dict, fee_in_base_if_unknown: bool) -> Fill:
        if order.get("filled") is None or order.get("average") is None:
            order = self.ex.fetch_order(order["id"], self.symbol)
        fees = order.get("fees") or ([order["fee"]] if order.get("fee") else [])
        fee_base = sum(float(f.get("cost") or 0) for f in fees if f and f.get("currency") == self.base)
        fee_quote = sum(float(f.get("cost") or 0) for f in fees if f and f.get("currency") == self.quote)
        filled = float(order.get("filled") or 0)
        average = float(order.get("average") or order.get("price") or 0)
        if not fees:  # sin info de comisión: estimación conservadora
            if fee_in_base_if_unknown:
                fee_base = filled * self.fee
            else:
                fee_quote = filled * average * self.fee
        return Fill(filled, average, fee_base, fee_quote)

    def min_cost(self, price: float | None = None) -> float:
        """Orden mínima en USDT: el mínimo de valor del exchange o la cantidad mínima × precio (lo mayor)."""
        limits = self.market.get("limits", {}) or {}
        cost_min = float((limits.get("cost") or {}).get("min") or 0.0)
        amount_min = float((limits.get("amount") or {}).get("min") or 0.0)
        if amount_min and price is None:
            price = self.last_price()
        return max(cost_min, amount_min * float(price or 0) * float(self.market.get("contractSize") or 1))


class ExchangeBroker(_ExchangeMixin, BaseBroker):
    """Spot real vía ccxt. En testnet usa el sandbox del exchange."""

    def __init__(self, cfg: dict, mode: str):
        params = _keys("TESTNET" if mode == "testnet" else "LIVE")
        params["options"] = _default_type(cfg["exchange"], "spot")
        ex = getattr(ccxt, cfg["exchange"])(params)
        if mode == "testnet":
            ex.set_sandbox_mode(True)
        else:
            apply_api_domain(ex, cfg)
        ex.load_markets()
        super().__init__(cfg, ex, public_exchange(cfg["exchange"], "spot"))
        self.market = ex.market(self.symbol)
        log.info("Conectado a %s spot (%s)", cfg["exchange"], mode)

    def _bal(self, currency: str, kind: str = "free") -> float:
        bal = self.ex.fetch_balance()
        return float(bal.get(currency, {}).get(kind) or 0.0)

    def quote_free(self) -> float:
        return self._bal(self.quote)

    def base_free(self) -> float:
        return self._bal(self.base)

    def base_total(self) -> float:
        """Incluye lo bloqueado en órdenes límite abiertas (tuyas o del bot)."""
        return self._bal(self.base, "total")

    def market_buy(self, qty: float) -> Fill:
        amount = float(self.ex.amount_to_precision(self.symbol, qty))
        if amount <= 0:
            raise ccxt.InvalidOrder("cantidad demasiado pequeña tras redondeo")
        return self._to_fill(self.ex.create_market_buy_order(self.symbol, amount, self._order_params()), True)

    def market_sell(self, qty: float) -> Fill:
        amount = float(self.ex.amount_to_precision(self.symbol, min(qty, self.base_free())))
        if amount <= 0:
            raise ccxt.InvalidOrder("no hay saldo para vender")
        return self._to_fill(self.ex.create_market_sell_order(self.symbol, amount, self._order_params()), True)


class FuturesBroker(_ExchangeMixin, BaseBroker):
    """Futuros perpetuos lineales (USDT) vía ccxt. En testnet usa Binance Demo Trading."""

    def __init__(self, cfg: dict, mode: str, exchange: ccxt.Exchange | None = None):
        if exchange is None:
            params = _keys("DEMO" if mode == "testnet" else "LIVE")
            params["options"] = _default_type(cfg["exchange"], "futures")
            exchange = getattr(ccxt, cfg["exchange"])(params)
            if mode == "testnet":
                if cfg["exchange"].startswith("binance"):
                    exchange.enable_demo_trading(True)   # demo.binance.com (Futures Demo Trading)
                else:
                    exchange.set_sandbox_mode(True)
            else:
                apply_api_domain(exchange, cfg)
            exchange.load_markets()
            data_ex = public_exchange(cfg["exchange"], "futures")
        else:
            data_ex = exchange
        super().__init__(cfg, exchange, data_ex)
        self.market = self.ex.market(self.symbol)
        log.info("Conectado a %s futuros %s (%s)", cfg["exchange"], self.symbol, mode)

    def setup(self, leverage: float) -> None:
        """Modo de una sola posición (one-way), margen aislado y apalancamiento fijo."""
        if leverage > MAX_LEVERAGE:
            raise SystemExit(f"Apalancamiento {leverage}x supera el tope de {MAX_LEVERAGE}x.")
        try:
            if self.ex.fetch_position_mode(self.symbol).get("hedged"):
                raise SystemExit("Tu cuenta de futuros está en modo Cobertura (Hedge Mode). Cámbiala a "
                                 "'Una sola dirección' (One-way) en Preferencias de futuros de Binance.")
        except ccxt.NotSupported:
            pass
        mode = self.cfg["futures"].get("margin_mode", "isolated")
        try:
            self.ex.set_margin_mode(mode, self.symbol)
        except ccxt.ExchangeError as e:   # "No need to change margin type" = ya estaba así
            if "no need" not in str(e).lower():
                log.warning("No se pudo poner margen %s (¿hay posición abierta?): %s", mode, e)
        self.ex.set_leverage(int(leverage), self.symbol)
        log.info("%s: margen %s, apalancamiento %sx", self.symbol, mode, int(leverage))

    def quote_free(self) -> float:
        bal = self.ex.fetch_balance()
        return float(bal.get(self.quote, {}).get("free") or 0.0)

    def position_contracts(self) -> float:
        """Tamaño firmado de la posición en el exchange (+ largo, − corto, 0 sin posición)."""
        for p in self.ex.fetch_positions([self.symbol]):
            if p.get("symbol") != self.symbol:
                continue
            n = float(p.get("contracts") or 0) * float(self.market.get("contractSize") or 1)
            return n if p.get("side") != "short" else -n
        return 0.0

    def position_entry(self) -> float | None:
        """Precio de entrada de la posición abierta en el exchange (None si no hay)."""
        for p in self.ex.fetch_positions([self.symbol]):
            if p.get("symbol") == self.symbol and float(p.get("contracts") or 0):
                return float(p.get("entryPrice") or 0) or None
        return None

    def open_position(self, side: int, qty: float) -> Fill:
        amount = float(self.ex.amount_to_precision(self.symbol, qty))
        if amount <= 0:
            raise ccxt.InvalidOrder("cantidad demasiado pequeña tras redondeo")
        order = self.ex.create_order(self.symbol, "market", "buy" if side == 1 else "sell", amount,
                                     None, self._order_params())
        return self._to_fill(order, False)

    def close_position(self, pos) -> Fill:
        amount = float(self.ex.amount_to_precision(self.symbol, pos.qty))
        order = self.ex.create_order(self.symbol, "market", "sell" if pos.side == 1 else "buy", amount,
                                     None, self._order_params(reduceOnly=True))
        return self._to_fill(order, False)

    def place_protection(self, pos) -> tuple[str | None, str | None]:
        """Coloca stop-loss y take-profit en el exchange (condicionales, reduceOnly)."""
        amount = float(self.ex.amount_to_precision(self.symbol, pos.qty))
        close_side = "sell" if pos.side == 1 else "buy"
        stop = self.ex.create_order(self.symbol, "market", close_side, amount, None, self._order_params(
            stopLossPrice=float(self.ex.price_to_precision(self.symbol, pos.stop)), reduceOnly=True))
        take = self.ex.create_order(self.symbol, "market", close_side, amount, None, self._order_params(
            takeProfitPrice=float(self.ex.price_to_precision(self.symbol, pos.take)), reduceOnly=True))
        return stop.get("id"), take.get("id")

    def cancel_protection(self, pos) -> None:
        for oid in (pos.stop_id, pos.take_id):
            if not oid:
                continue
            try:
                self.ex.cancel_order(oid, self.symbol, {"trigger": True})
            except (ccxt.OrderNotFound, ccxt.InvalidOrder):
                pass  # ya se ejecutó o se canceló


def make_broker(cfg: dict, mode: str):
    if mode == "dry-run":
        return PaperBroker(cfg)
    if mode in ("testnet", "live"):
        if cfg.get("market") == "futures":
            return FuturesBroker(cfg, mode)
        return ExchangeBroker(cfg, mode)
    raise ValueError(f"Modo desconocido: {mode}")
