"""Carga de configuración y logging."""
from __future__ import annotations

import logging
import os
from pathlib import Path

import yaml
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
MAX_LEVERAGE = 8  # tope absoluto: ninguna configuración puede pasar de aquí


ROLL_N = 4  # (compatibilidad) modo "cada hora" con velas de 4h: 4 velas de 1h
KLINE_MINUTES = [1, 3, 5, 15, 30, 60, 120, 240, 360, 480, 720, 1440]   # velas que da Binance
STRATEGY_TF = ["15m", "30m", "1h", "2h", "4h", "6h", "12h", "1d"]       # velas con las que decide el modelo
DECISION_CHOICES = ["15s", "30s", "1m", "3m", "5m", "15m", "30m", "1h", "2h", "4h", "6h", "12h"]
MIN_DECISION_SECONDS = 15
MAX_EVAL_ROWS = 400_000     # tope de velas base para entrenar/evaluar (3 años de 5m ≈ 315.000)
MAX_OFFSETS = 48            # como mucho 48 series desfasadas por vela


def tf_minutes(tf: str) -> int:
    tf = str(tf).strip().lower()
    unit, n = tf[-1], int(tf[:-1])
    return n * {"m": 1, "h": 60, "d": 1440, "w": 10080}[unit]


def minutes_tf(m: int) -> str:
    return f"{m // 1440}d" if m % 1440 == 0 else f"{m // 60}h" if m % 60 == 0 else f"{m}m"


def dur_seconds(x) -> int:
    """'15s', '1m', '1h' → segundos. Un número solo = minutos (configs de antes). 'cierre'/0 → 0."""
    if x is None:
        return 0
    if isinstance(x, (int, float)):
        return int(x) * 60
    x = str(x).strip().lower()
    if x in ("", "0", "cierre", "al cierre", "close"):
        return 0
    if x.isdigit():
        return int(x) * 60
    return int(x[:-1]) * {"s": 1, "m": 60, "h": 3600, "d": 86400}[x[-1]]


def seconds_label(sec: int) -> str:
    if sec % 3600 == 0:
        return f"{sec // 3600}h"
    return f"{sec // 60}m" if sec % 60 == 0 else f"{sec}s"


def decision_seconds(cfg: dict) -> int:
    """Cada cuántos segundos decide el bot entre cierres de vela. 0 = solo al cierre de cada vela.

    strategy.decide_every ('15s', '5m', '1h'...) manda; si no está, decision_minutes (configs de diciembre)
    y si tampoco, hourly_decisions: true = cada hora.
    """
    T = tf_minutes(cfg.get("timeframe", "4h")) * 60
    s = cfg.get("strategy", {}) or {}
    if s.get("decide_every") is not None:
        d = dur_seconds(s["decide_every"])
    elif s.get("decision_minutes") is not None:
        d = dur_seconds(int(s["decision_minutes"]))
    else:
        d = 3600 if s.get("hourly_decisions") else 0
    if d == 0 or d >= T:
        return 0
    if d < MIN_DECISION_SECONDS:
        raise SystemExit(f"El tiempo mínimo de decisión es {MIN_DECISION_SECONDS} segundos.")
    if seconds_label(d) not in DECISION_CHOICES or T % d:
        raise SystemExit(f"No se puede decidir cada {seconds_label(d)} con velas de {cfg['timeframe']}: "
                         f"elige uno de {', '.join(DECISION_CHOICES)} que divida exacto a la vela.")
    return d


def decision_minutes(cfg: dict) -> int:
    """Velas base (en minutos) con que se arman, entrenan y EVALÚAN las velas desfasadas. 0 = no aplica.

    Es el intervalo de Binance más pequeño que sea ≥ el tiempo de decisión, divida exacto a la vela, no pase
    de 48 series desfasadas y no supere ~400.000 velas de historia. Si el bot decide más seguido que esto
    (p. ej. cada 15 s), en vivo arma la vela "hasta este momento" con velas de 1m y el precio actual.
    """
    d = decision_seconds(cfg)
    if not d:
        return 0
    T = tf_minutes(cfg["timeframe"])
    floor = max(d / 60, T / MAX_OFFSETS, cfg.get("history_days", 1095) * 1440 / MAX_EVAL_ROWS)
    for k in KLINE_MINUTES:
        if k >= floor and k < T and T % k == 0:
            return k
    return 0


def sub_interval(cfg: dict) -> bool:
    """True si en vivo decide más seguido que las velas base (ventana 'hasta ahora' con velas de 1m)."""
    d, k = decision_seconds(cfg), decision_minutes(cfg)
    return bool(d and k and d < k * 60)


def hourly(cfg: dict) -> bool:
    """True si decide más seguido que el cierre de la vela (velas desfasadas)."""
    return decision_minutes(cfg) > 0


def roll_n(cfg: dict) -> int:
    """Cuántas velas base forman una vela (4 de 1h o 48 de 5m para 4h); 1 si no aplica."""
    k = decision_minutes(cfg)
    return tf_minutes(cfg["timeframe"]) // k if k else 1


def base_timeframe(cfg: dict) -> str:
    """Velas que se descargan: las velas base de las series desfasadas, o las de la estrategia."""
    k = decision_minutes(cfg)
    return minutes_tf(k) if k else cfg["timeframe"]


def tag_suffix(sec: int) -> str:
    if not sec:
        return ""
    if sec == 3600:
        return "_rh"
    return f"_r{sec // 60}m" if sec % 60 == 0 else f"_r{sec}s"


def control_suffix(sec: int) -> str:
    """Sufijo de los archivos STOP_/PANIC_ (el de 1 hora sigue siendo -H)."""
    if not sec:
        return ""
    if sec == 3600:
        return "-H"
    return f"-M{sec // 60}" if sec % 60 == 0 else f"-S{sec}"


def decision_label(sec: int) -> str:
    if not sec:
        return "decide al cierre de cada vela"
    if sec == 3600:
        return "decide cada hora"
    if sec % 3600 == 0:
        return f"decide cada {sec // 3600} h"
    return f"decide cada {sec // 60} min" if sec % 60 == 0 else f"decide cada {sec} s"


def symbol_tag(cfg: dict) -> str:
    tag = f"{cfg['exchange']}_{cfg['symbol'].replace('/', '-')}_{cfg['timeframe']}"
    tag += "_fut" if cfg.get("market") == "futures" else ""
    return tag + tag_suffix(decision_seconds(cfg))


def ccxt_symbol(symbol: str, market: str) -> str:
    """BTC/USDT en spot; BTC/USDT:USDT en futuros perpetuos lineales (formato unificado de ccxt)."""
    if market == "futures" and ":" not in symbol:
        return f"{symbol}:{symbol.split('/')[1]}"
    return symbol


def leverage(cfg: dict) -> float:
    if cfg.get("market") != "futures":
        return 1.0
    return float(min(max(cfg["futures"]["leverage"], 1), MAX_LEVERAGE))


def load_config(path: str | os.PathLike = "config.yaml", symbol: str | None = None,
                capital: float | None = None, market: str | None = None,
                decision=None, timeframe: str | None = None, lev: int | None = None) -> dict:
    """decision: cada cuánto decide este bot ('15s', '5m', '1h', 'cierre'; un número = minutos).
    timeframe: velas de este bot ('15m'...'1d'). None = lo de config.yaml."""
    load_dotenv(ROOT / ".env")
    p = Path(path)
    if not p.is_absolute():
        p = ROOT / p
    if not p.exists() and p.name == "config.yaml" and (p.parent / "config.default.yaml").exists():
        import shutil   # instalación nueva o actualización desde un ZIP sin config.yaml
        shutil.copy(p.parent / "config.default.yaml", p)
    if not p.is_absolute():
        p = ROOT / p
    with open(p, encoding="utf-8") as fh:
        cfg = yaml.safe_load(fh)
    cfg.setdefault("market", "spot")
    if symbol:
        cfg["symbol"] = symbol.upper().split(":")[0]
    if market:
        cfg["market"] = market
    if capital is not None:   # el filtro de calidad y la práctica se prueban con el MISMO capital del bot
        cfg["live"]["max_capital_quote"] = float(capital)
        cfg["dry_run"]["starting_quote"] = float(capital)
    if timeframe:
        cfg["timeframe"] = str(timeframe).strip().lower()
    if tf_minutes(cfg["timeframe"]) >= 10080:
        raise SystemExit("Velas de 1 semana: el modelo necesita ~200 velas para sus indicadores y ~300 para "
                         "aprender (unos 10 años). Ninguna moneda tiene tanta historia en futuros. Usa 1d o menos.")
    if cfg["timeframe"] not in STRATEGY_TF:
        raise SystemExit(f"Velas de {cfg['timeframe']} no soportadas: usa {', '.join(STRATEGY_TF)}.")
    if tf_minutes(cfg["timeframe"]) >= 1440:   # 1d: ~1.000 velas para indicadores y entrenamiento
        cfg["history_days"] = max(int(cfg.get("history_days", 0)), 2000)
    if lev is not None:   # apalancamiento de este bot (1x a 8x)
        cfg["futures"]["leverage"] = int(lev)
    if decision is not None:
        cfg["strategy"]["decide_every"] = (str(decision) if not str(decision).isdigit()
                                           else seconds_label(int(decision) * 60) if int(decision) else "cierre")
    decision_seconds(cfg)   # valida
    if cfg["market"] not in ("spot", "futures"):
        raise SystemExit(f"market debe ser 'spot' o 'futures', no '{cfg['market']}'.")
    if cfg["market"] == "futures":
        if cfg["futures"]["leverage"] > MAX_LEVERAGE:
            raise SystemExit(f"Apalancamiento {cfg['futures']['leverage']}x supera el tope de {MAX_LEVERAGE}x.")
    cfg["ccxt_symbol"] = ccxt_symbol(cfg["symbol"], cfg["market"])
    tag = symbol_tag(cfg)
    # Rutas relativas a la raíz del proyecto, una por moneda y mercado
    for key, val in cfg["paths"].items():
        full = ROOT / val.format(tag=tag)
        (full if key == "data_dir" else full.parent).mkdir(parents=True, exist_ok=True)
        cfg["paths"][key] = str(full)
    return cfg


def fee(cfg: dict) -> float:
    return cfg["futures"]["fee"] if cfg.get("market") == "futures" else cfg["costs"]["fee"]


def setup_logging(log_path: str | None = None, level: int = logging.INFO) -> logging.Logger:
    handlers: list[logging.Handler] = [logging.StreamHandler()]
    if log_path:
        handlers.append(logging.FileHandler(log_path, encoding="utf-8"))
    logging.basicConfig(
        level=level,
        format="%(asctime)s | %(levelname)-7s | %(message)s",
        handlers=handlers,
        force=True,
    )
    return logging.getLogger("bot")
