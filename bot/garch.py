"""Pronóstico de volatilidad GARCH(1,1), sin mirar el futuro.

GARCH no predice HACIA DÓNDE va el precio, sino CUÁNTO se va a mover en la próxima vela:
    varianza(t+1) = omega + alpha * (retorno_t - mu)^2 + beta * varianza(t)
Después de un movimiento fuerte, espera más movimiento; en calma, espera calma.

Los parámetros se estiman con las últimas `window` velas y se vuelven a estimar cada `step` velas.
El valor de la vela t usa solo retornos hasta t (con el cierre de t ya conocido).
"""
from __future__ import annotations

import numpy as np
import pandas as pd
from scipy.optimize import minimize
from scipy.signal import lfilter

DEFAULTS = {"window": 400, "step": 100}


def _variances(e2: np.ndarray, omega: float, alpha: float, beta: float, s0: float) -> np.ndarray:
    """s2[t] = varianza del retorno t con información hasta t-1."""
    x = omega + alpha * np.r_[s0, e2[:-1]]
    s2, _ = lfilter([1.0], [1.0, -beta], x, zi=[beta * s0])
    return np.maximum(s2, 1e-12)


def _unpack(th: np.ndarray, var: float) -> tuple[float, float, float, float]:
    th = np.clip(th, -30, 30)
    mu = th[0]
    pers = 0.999 / (1 + np.exp(-th[2]))          # alpha + beta < 1 (estacionario)
    alpha = pers / (1 + np.exp(-th[3]))
    beta = pers - alpha
    omega = var * (1 - pers) * np.exp(th[1])     # escala alrededor de la varianza de la muestra
    return mu, omega, alpha, beta


def fit(r: np.ndarray) -> tuple[float, float, float, float]:
    """Máxima verosimilitud (normal). r: retornos en %. Devuelve mu, omega, alpha, beta."""
    var = float(np.var(r))

    def nll(th):
        mu, om, a, b = _unpack(th, var)
        e2 = (r - mu) ** 2
        s2 = _variances(e2, om, a, b, var)
        return 0.5 * np.sum(np.log(s2) + e2 / s2)

    x0 = np.array([float(np.mean(r)), 0.0, 2.5, -1.5])   # persistencia ~0.92, alpha ~0.17·pers
    res = minimize(nll, x0, method="L-BFGS-B")
    return _unpack(res.x if np.isfinite(res.fun) else x0, var)


def forecast(close: pd.Series, window: int = 400, step: int = 100) -> pd.Series:
    """Volatilidad pronosticada para la PRÓXIMA vela (en unidades de retorno logarítmico)."""
    r = (np.log(close).diff() * 100).to_numpy()
    n = len(r)
    out = np.full(n, np.nan)
    for b in range(window + 1, n, step):
        e = min(b + step, n)
        hist = r[b - window:b]
        if not np.isfinite(hist).all():
            continue
        mu, om, a, be = fit(hist)
        seg = r[b - window:e]
        e2 = (seg - mu) ** 2
        s2 = _variances(e2, om, a, be, float(np.var(hist)))
        nxt = om + a * e2 + be * s2                     # varianza de t+1 con información hasta t
        out[b:e] = np.sqrt(nxt[window:]) / 100
    return pd.Series(out, index=close.index, name="garch_vol")


def stop_scale(close: pd.Series, g: pd.Series, lo: float = 0.5, hi: float = 2.0) -> pd.Series:
    """Cuánto más (o menos) movimiento espera GARCH que el que hubo en las últimas ~14 velas."""
    lr = np.log(close).diff()
    realized = np.sqrt((lr ** 2).ewm(alpha=1 / 14, adjust=False).mean())
    return (g / realized).clip(lo, hi)
