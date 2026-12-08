"""Lógica del panel (sin interfaz): config, validación, procesos y estado de los bots."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import time
import sys
from datetime import datetime
from pathlib import Path

import pandas as pd
import psutil
from dotenv import dotenv_values
from ruamel.yaml import YAML

import re

from .config import (DECISION_CHOICES, MAX_LEVERAGE, ROOT, STRATEGY_TF, control_suffix, decision_label,
                     decision_seconds, dur_seconds, seconds_label, tag_suffix, tf_minutes)

CONFIG = ROOT / "config.yaml"
DEFAULT_CONFIG = ROOT / "config.default.yaml"
BACKUP_DIR = ROOT / "backups"
STATE_DIR = ROOT / "state"
LOG_DIR = ROOT / "logs"
MODEL_DIR = ROOT / "models"
DATA_DIR = ROOT / "data"
ARCHIVE_DIR = ROOT / "archivo"     # bots quitados de la lista (se pueden recuperar moviendo los archivos)

_yaml = YAML()
_yaml.preserve_quotes = True
_yaml.width = 120


# ---------------------------------------------------------------- config
def read_config(path: Path | None = None):
    path = path or CONFIG
    if not Path(path).exists() and Path(path) == CONFIG and DEFAULT_CONFIG.exists():
        shutil.copy(DEFAULT_CONFIG, path)   # instalación nueva: se crea con los valores recomendados
    with open(path, encoding="utf-8") as fh:
        return _yaml.load(fh)


def get_in(cfg, path: tuple, default=None):
    """Valor en la ruta; `default` si falta (configs viejas sin las opciones nuevas)."""
    for k in path:
        if not hasattr(cfg, "get") or k not in cfg:
            return default
        cfg = cfg[k]
    return cfg


def set_in(cfg, path: tuple, value) -> None:
    for k in path[:-1]:
        if k not in cfg or cfg[k] is None:
            cfg[k] = {}
        cfg = cfg[k]
    cfg[path[-1]] = value


def save_config(cfg, path: Path | None = None) -> Path | None:
    """Guarda conservando los comentarios. Antes hace una copia en backups/."""
    path = path or CONFIG
    backup = None
    if path.exists():
        BACKUP_DIR.mkdir(exist_ok=True)
        backup = BACKUP_DIR / f"config_{datetime.now():%Y%m%d_%H%M%S}.yaml"
        shutil.copy2(path, backup)
    tmp = path.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as fh:
        _yaml.dump(cfg, fh)
    tmp.replace(path)
    return backup


def restore_defaults(path: Path | None = None) -> Path | None:
    return save_config(read_config(DEFAULT_CONFIG), path)


# ---------------------------------------------------------------- validación
def validate(cfg) -> tuple[list[str], list[str]]:
    """Devuelve (errores que impiden guardar, advertencias)."""
    e, w = [], []
    s, r, lab, c, lv = cfg["strategy"], cfg["risk"], cfg["label"], cfg["costs"], cfg["live"]
    g = cfg["auto"]["gate"]

    if "/" not in str(cfg["symbol"]):
        e.append("El símbolo debe tener el formato MONEDA/COTIZACIÓN, p. ej. SOL/USDT.")
    if not 0 <= s["exit_threshold"] < s["enter_threshold"] < 1:
        e.append("Debe cumplirse 0 ≤ umbral de salida < umbral de entrada < 1 (0 = sin salida anticipada).")
    if s["atr_stop_mult"] <= 0 or s["atr_take_mult"] <= 0:
        e.append("Los múltiplos de ATR deben ser positivos.")
    if not 0 < r["risk_per_trade"] <= 0.05:
        e.append("El riesgo por operación debe estar entre 0% y 5%.")
    if not 0 < r["max_position_pct"] <= 1:
        e.append("La posición máxima debe estar entre 0% y 100%.")
    if not 0 < r["max_daily_loss_pct"] < r["max_drawdown_pct"] <= 0.5:
        e.append("Debe cumplirse 0 < pérdida diaria máx. < drawdown máx. ≤ 50%.")
    if lv["max_capital_quote"] <= 0:
        e.append("El capital máximo debe ser positivo.")
    if lv["poll_seconds"] < 5:
        e.append("Revisar el precio cada menos de 5 s puede superar los límites de la API.")
    if lab["horizon"] < 1 or s["max_hold_bars"] < 1:
        e.append("El horizonte y el máximo de velas en posición deben ser ≥ 1.")
    f = cfg.get("futures", {})
    if f:
        if not 1 <= f["leverage"] <= MAX_LEVERAGE:
            e.append(f"El apalancamiento debe estar entre 1x y {MAX_LEVERAGE}x.")
        elif f["leverage"] > 3:
            w.append(f"A {f['leverage']}x la liquidación queda a ~{100 / f['leverage'] - 0.5:.0f}% del precio: el bot "
                     "descartará las entradas con stop amplio y un salto brusco puede liquidar antes del stop.")
        if f["liq_buffer"] < 1.2:
            e.append("El margen de seguridad de liquidación debe ser al menos 1.2 (liquidación más lejos que el stop).")
        if not f.get("exchange_stops", True):
            w.append("Sin stops en el exchange, una posición apalancada queda desprotegida si tu PC se "
                     "apaga o pierde internet.")
        if f.get("margin_mode") == "cross":
            w.append("Con margen cruzado, una liquidación puede consumir TODO el saldo de futuros de la "
                     "cuenta, no solo el de esa posición. Se recomienda aislado.")
        if f["fee"] < 0.0002:
            w.append("Comisión de futuros menor a 0.02%: revisa que sea la real (Binance taker: 0.05%).")

    breakeven = s["atr_stop_mult"] / (s["atr_stop_mult"] + s["atr_take_mult"])
    if s["enter_threshold"] <= breakeven + 0.02:
        w.append(f"Con stop {s['atr_stop_mult']}×ATR y take {s['atr_take_mult']}×ATR el punto de "
                 f"equilibrio es P≈{breakeven:.2f}. El umbral de entrada {s['enter_threshold']:.2f} "
                 "deja poco margen para las comisiones.")
    if (lab["take_mult"], lab["stop_mult"]) != (s["atr_take_mult"], s["atr_stop_mult"]):
        w.append("Las barreras de la etiqueta no coinciden con el stop/take de la estrategia: "
                 "el modelo aprende una cosa y el bot opera otra.")
    if lab["horizon"] != s["max_hold_bars"]:
        w.append("El horizonte de la etiqueta no coincide con el máximo de velas en posición.")
    if r["risk_per_trade"] > 0.02:
        w.append("Arriesgar más de 2% por operación es agresivo.")
    if r.get("min_order_bump") and r.get("max_risk_if_bumped", 0) > 0.05:
        w.append("En modo cuenta pequeña, arriesgar más de 5% por operación al subir al mínimo es agresivo.")
    if lv["max_capital_quote"] < 2 * r["min_notional"] and not r.get("min_order_bump"):
        w.append("Con este capital casi ninguna orden llegará al mínimo del exchange: activa el modo cuenta pequeña.")
    if c["fee"] < 0.001:
        w.append("Comisión menor a 0.1%: asegúrate de que sea tu comisión real (con descuento BNB "
                 "es 0.075%). Subestimarla infla el backtest.")
    if g["min_sharpe"] < 0.5 or g["min_auc"] < 0.52 or g["max_drawdown"] < -0.25:
        w.append("Relajaste el filtro de calidad: aumenta el riesgo de operar modelos sin ventaja real.")
    return e, w


RETRAIN_KEYS = ("label", "model", "timeframe")


def needs_retrain(old, new) -> bool:
    if any(_plain(old[k]) != _plain(new[k]) for k in RETRAIN_KEYS):
        return True
    if _plain(old.get("volatility") or {}) != _plain(new.get("volatility") or {}) and \
            bool((old.get("volatility") or {}).get("garch_features")) != bool((new.get("volatility") or {}).get("garch_features")):
        return True
    return old.get("futures", {}).get("allow_short") != new.get("futures", {}).get("allow_short")


def _plain(x):
    return json.loads(json.dumps(x, default=str))


# ---------------------------------------------------------------- .env (sin mostrar valores)
KEY_PREFIXES = ("LIVE_", "TESTNET_", "DEMO_")
LIVE_PHRASE = "SI_ENTIENDO_EL_RIESGO"
KEY_KINDS = {   # prefijo en .env → nombre para el usuario
    "LIVE": "Binance real (dinero real)",
    "DEMO": "Binance Demo Trading (futuros de práctica)",
    "TESTNET": "Binance Spot Testnet (spot de práctica)",
}


def env_status() -> dict:
    # el archivo manda sobre el entorno del proceso (que puede tener claves viejas de antes de editarlas)
    env = {**{k: v for k, v in os.environ.items() if k.startswith(KEY_PREFIXES)}, **dotenv_values(ROOT / ".env")}
    return {
        "testnet_keys": bool(env.get("TESTNET_API_KEY") and env.get("TESTNET_API_SECRET")),
        "demo_keys": bool(env.get("DEMO_API_KEY") and env.get("DEMO_API_SECRET")),
        "live_keys": bool(env.get("LIVE_API_KEY") and env.get("LIVE_API_SECRET")),
        "live_confirm": env.get("LIVE_TRADING_CONFIRM") == "SI_ENTIENDO_EL_RIESGO",
        "env_exists": (ROOT / ".env").exists(),
    }


def _env_file() -> Path:
    p = ROOT / ".env"
    if not p.exists():
        ex = ROOT / ".env.example"
        p.write_text(ex.read_text(encoding="utf-8") if ex.exists() else "", encoding="utf-8")
    return p


def check_key_format(key: str, secret: str) -> list[str]:
    """Problemas evidentes al pegar (no valida contra Binance: para eso está 'Probar conexión')."""
    probs = []
    for name, v in (("API Key", key), ("Secret Key", secret)):
        if not v:
            probs.append(f"Falta la {name}.")
        elif any(c.isspace() for c in v):
            probs.append(f"La {name} tiene espacios: cópiala de nuevo sin espacios ni saltos de línea.")
        elif not v.isalnum():
            probs.append(f"La {name} tiene caracteres raros: debe ser solo letras y números.")
        elif len(v) != 64:
            probs.append(f"La {name} tiene {len(v)} caracteres; las de Binance tienen 64. ¿Se copió completa?")
    if key and key == secret:
        probs.append("La API Key y la Secret Key son iguales: pegaste la misma dos veces.")
    return probs


def save_keys(kind: str, key: str, secret: str) -> None:
    """Guarda las claves en .env (solo en este PC). Nunca se vuelven a mostrar."""
    from dotenv import set_key
    p = _env_file()
    set_key(p, f"{kind}_API_KEY", key.strip(), quote_mode="never")
    set_key(p, f"{kind}_API_SECRET", secret.strip(), quote_mode="never")
    os.environ.pop(f"{kind}_API_KEY", None)
    os.environ.pop(f"{kind}_API_SECRET", None)


def delete_keys(kind: str) -> None:
    from dotenv import set_key
    p = _env_file()
    set_key(p, f"{kind}_API_KEY", "", quote_mode="never")
    set_key(p, f"{kind}_API_SECRET", "", quote_mode="never")
    os.environ.pop(f"{kind}_API_KEY", None)
    os.environ.pop(f"{kind}_API_SECRET", None)


def set_live_confirm(on: bool) -> None:
    from dotenv import set_key
    set_key(_env_file(), "LIVE_TRADING_CONFIRM", LIVE_PHRASE if on else "", quote_mode="never")
    os.environ.pop("LIVE_TRADING_CONFIRM", None)


# ---------------------------------------------------------------- actualizaciones desde GitHub
def _updater():
    import importlib.util
    spec = importlib.util.spec_from_file_location("actualizar", Path(__file__).resolve().parents[1] / "actualizar.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def check_update(timeout: float = 15) -> dict:
    """{'local','remote','newer','message','date','repo','git'} o {'error': texto}."""
    up = _updater()
    if os.environ.get("BOT_SIN_ACTUALIZACIONES"):  # pruebas / sin internet
        return {"error": "Búsqueda de actualizaciones desactivada.", "local": up.local_version()}
    try:
        return up.check_github(timeout=timeout)
    except up.UpdateError as e:
        return {"error": str(e), "local": up.local_version()}
    except Exception as e:  # noqa: BLE001
        return {"error": f"No se pudo revisar ({type(e).__name__}).", "local": up.local_version()}


def local_version() -> str:
    return _updater().local_version()


def has_update_token() -> bool:
    return bool((dotenv_values(ROOT / ".env").get("UPDATE_TOKEN") or "").strip()) if (ROOT / ".env").exists() else False


def save_update_token(token: str) -> None:
    from dotenv import set_key
    set_key(_env_file(), "UPDATE_TOKEN", token.strip(), quote_mode="never")


def run_update_cmd(timeout: int = 900) -> tuple[int, str]:
    """Descarga e instala la última versión (python actualizar.py --github). Los bots deben estar detenidos."""
    res = subprocess.run([sys.executable, "actualizar.py", "--github"], cwd=str(ROOT), capture_output=True,
                         text=True, timeout=timeout, encoding="utf-8", errors="replace", env=_utf8_env())
    return res.returncode, (res.stdout + res.stderr).strip()


# ---------------------------------------------------------------- procesos
def _utf8_env(**extra) -> dict:
    """Entorno para los procesos hijos: Python en modo UTF-8 (evita errores de cp1252 en Windows).
    Sin las claves del entorno del panel: así el hijo las lee del .env y toma las recién guardadas."""
    base = {k: v for k, v in os.environ.items() if not k.startswith(KEY_PREFIXES)}
    return {**base, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8", **extra}


def bot_decision(cfg, decision=None, timeframe: str | None = None) -> int:
    """Segundos entre decisiones para un bot (0 = al cierre de cada vela): el elegido al iniciarlo o el de
    config.yaml. decision: '15s', '5m', '1h', 'cierre' o un número de minutos."""
    c = {"timeframe": timeframe or cfg.get("timeframe"), "strategy": dict(cfg.get("strategy", {}) or {})}
    if decision is not None:
        c["strategy"]["decide_every"] = decision if not str(decision).isdigit() else (
            seconds_label(int(decision) * 60) if int(decision) else "cierre")
    return decision_seconds(c)


def decision_options(timeframe: str) -> list[str]:
    """Tiempos de decisión válidos para unas velas: 'cierre' y los que dividen exacto a la vela."""
    T = tf_minutes(timeframe) * 60
    return ["cierre"] + [d for d in reversed(DECISION_CHOICES) if dur_seconds(d) < T and T % dur_seconds(d) == 0]


def tag_for(cfg, symbol: str, market: str = "spot", decision=None, timeframe: str | None = None) -> str:
    tf = timeframe or cfg["timeframe"]
    tag = f"{cfg['exchange']}_{symbol.upper().replace('/', '-')}_{tf}"
    tag += "_fut" if market == "futures" else ""
    return tag + tag_suffix(bot_decision(cfg, decision, tf))


def decision_of_tag(tag: str) -> int:
    """Segundos entre decisiones según el nombre del bot (_rh = 1 hora, _r5m, _r15s)."""
    if tag.endswith("_rh"):
        return 3600
    m = re.search(r"_r(\d+)([ms])$", tag)
    if not m:
        return 0
    return int(m.group(1)) * (60 if m.group(2) == "m" else 1)


def timeframe_of_tag(tag: str) -> str:
    parts = tag.split("_")
    return parts[2] if len(parts) > 2 else ""


def base_of_tag(tag: str) -> str:
    return re.sub(r"_(rh|r\d+[ms])$", "", tag)


def control_from_tag(tag: str) -> str:
    """Sufijo de STOP_/PANIC_ para un bot, igual al que usa el propio bot (p. ej. DOGE-USDT-FUT-H)."""
    sym = tag.split("_")[1] if "_" in tag else tag
    return sym + ("-FUT" if "_fut" in tag else "") + control_suffix(decision_of_tag(tag))


def request_stop_tag(tag: str, panic: bool = False) -> Path:
    f = ROOT / f"{'PANIC' if panic else 'STOP'}_{control_from_tag(tag)}"
    f.touch()
    return f


def control_name(symbol: str, market: str = "spot") -> str:
    """Sufijo de los archivos STOP_/PANIC_ (igual al que usa el bot)."""
    return symbol.upper().replace("/", "-") + ("-FUT" if market == "futures" else "")


def _launch_file(tag: str) -> Path:
    return STATE_DIR / f"{tag}.launch.json"


def _is_bot_process(pid: int | None) -> bool:
    if not pid or not psutil.pid_exists(pid):
        return False
    try:
        cmd = " ".join(psutil.Process(pid).cmdline())
    except (psutil.NoSuchProcess, psutil.AccessDenied):
        return False
    return "main.py" in cmd


def is_running(tag: str) -> bool:
    f = _launch_file(tag)
    if not f.exists():
        return False
    return _is_bot_process(json.loads(f.read_text(encoding="utf-8")).get("pid"))


def running_tags() -> list[str]:
    if not STATE_DIR.exists():
        return []
    return [p.name.removesuffix(".launch.json") for p in STATE_DIR.glob("*.launch.json")
            if not p.name.startswith("scan_") and is_running(p.name.removesuffix(".launch.json"))]


def start_bot(cfg, symbol: str, mode: str, capital: float, live_confirmed: bool = False,
              market: str = "spot", ignore_gate: bool = False, decision=None,
              timeframe: str | None = None, lev: int | None = None) -> int:
    symbol = symbol.upper()
    tf = timeframe or cfg["timeframe"]
    if tf not in STRATEGY_TF:
        raise RuntimeError(f"Velas de {tf} no soportadas: usa {', '.join(STRATEGY_TF)}.")
    tag = tag_for(cfg, symbol, market, decision, tf)
    if is_running(tag):
        raise RuntimeError(f"Ya hay un bot corriendo para {symbol} ({market}).")
    # dos bots en la misma moneda y mercado se pisarían (comparten saldo y, en futuros, la posición),
    # aunque usen otras velas u otro tiempo de decisión
    for other in running_tags():
        if other != tag and other.split("_")[1] == tag.split("_")[1] and ("_fut" in other) == ("_fut" in tag):
            raise RuntimeError(f"Ya hay otro bot de {symbol} ({market}) corriendo "
                               f"({timeframe_of_tag(other)}, {decision_label(decision_of_tag(other))}). Detenlo primero.")
    if lev is not None and not 1 <= int(lev) <= MAX_LEVERAGE:
        raise RuntimeError(f"El apalancamiento debe estar entre 1x y {MAX_LEVERAGE}x.")
    if mode == "live" and not live_confirmed:
        raise RuntimeError("Falta confirmar que entiendes que es dinero real.")
    if mode == "live" and ignore_gate:
        raise RuntimeError("Con dinero real el modelo tiene que pasar el filtro de calidad.")
    for name in ("STOP", "PANIC"):  # limpia órdenes de parada viejas de esta moneda
        (ROOT / f"{name}_{control_from_tag(tag)}").unlink(missing_ok=True)

    cmd = [sys.executable, "main.py", "auto", "--symbol", symbol, "--mode", mode,
           "--capital", str(capital), "--market", market, "--velas", tf]
    if lev is not None and market == "futures":
        cmd += ["--apalancamiento", str(int(lev))]
    if decision is not None:
        cmd += ["--decide-cada", seconds_label(bot_decision(cfg, decision, tf)) if bot_decision(cfg, decision, tf)
                else "cierre"]
    if mode == "live":
        cmd.append("--live")
    if ignore_gate:
        cmd.append("--ignore-gate")
    env = _utf8_env(BOT_PAUSE_ON_EXIT="1")
    kwargs: dict = {"cwd": str(ROOT), "env": env}
    if os.name == "nt":
        kwargs["creationflags"] = subprocess.CREATE_NEW_CONSOLE  # una ventana por bot
    else:
        LOG_DIR.mkdir(exist_ok=True)
        out = open(LOG_DIR / f"{tag}.console.log", "a", encoding="utf-8")
        kwargs.update(stdout=out, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                      start_new_session=True)
    proc = subprocess.Popen(cmd, **kwargs)
    STATE_DIR.mkdir(exist_ok=True)
    _launch_file(tag).write_text(json.dumps({
        "pid": proc.pid, "symbol": symbol, "mode": mode, "capital": capital, "market": market,
        "decision": decision_of_tag(tag), "timeframe": tf, "leverage": lev,
        "started": datetime.now().isoformat(timespec="seconds")}), encoding="utf-8")
    return proc.pid


def request_stop(symbol: str, panic: bool = False, market: str = "spot") -> Path:
    """Parada ordenada: el bot la ve en su siguiente ciclo (≤ poll_seconds)."""
    f = ROOT / f"{'PANIC' if panic else 'STOP'}_{control_name(symbol, market)}"
    f.touch()
    return f


def force_kill(tag: str) -> bool:
    f = _launch_file(tag)
    if not f.exists():
        return False
    pid = json.loads(f.read_text(encoding="utf-8")).get("pid")
    if not _is_bot_process(pid):
        return False
    p = psutil.Process(pid)
    for child in p.children(recursive=True):
        child.terminate()
    p.terminate()
    return True


# ---------------------------------------------------------------- estado
def list_bots(cfg) -> list[dict]:
    """Todas las monedas con estado, modelo o lanzamiento registrado."""
    tags = set()
    for d, pattern in ((STATE_DIR, "*.json"), (MODEL_DIR, "*.joblib")):
        if d.exists():
            for p in d.glob(pattern):
                if not p.name.startswith("scan_"):      # los escaneos en segundo plano no son bots
                    tags.add(p.name.split(".")[0])
    rows = []
    for tag in sorted(tags):
        st = read_state(tag) or {}
        launch = _launch_file(tag)
        lj = json.loads(launch.read_text(encoding="utf-8")) if launch.exists() else {}
        pos = st.get("position") or {}
        trades = st.get("trades") or []
        pnl = sum(t["pnl"] for t in trades if t.get("pnl") is not None)
        gate = read_gate(tag)
        rows.append({
            "tag": tag,
            "moneda": tag.split("_")[1].replace("-", "/") if "_" in tag else tag,
            "mercado": "futures" if "_fut" in tag else "spot",
            "cada_hora": decision_of_tag(tag) > 0,
            "decide": decision_label(decision_of_tag(tag)) if decision_of_tag(tag) else "",
            "velas": timeframe_of_tag(tag),
            "lado": {1: "LARGO", -1: "CORTO"}.get(pos.get("side", 1)) if (pos.get("qty") or 0) > 0 else "",
            "corriendo": (running := is_running(tag)),
            "modo": st.get("mode") or lj.get("mode", ""),
            # si la ventana se cerró de golpe, el estado guardado sigue diciendo "corriendo"
            "estado": ("cerrado sin avisar" if not running and st.get("status") == "corriendo"
                       else st.get("status", "")),
            "capital": st.get("cash") if st.get("cash") is not None else lj.get("capital"),
            "en_posicion": (pos.get("qty") or 0) > 0,
            "operaciones": len(trades),
            "pnl": pnl,
            "filtro": None if gate is None else gate.get("passed"),
            "por_que": gate_reasons(gate),
            "latido": st.get("heartbeat"),
        })
    return rows


def read_state(tag: str) -> dict | None:
    p = STATE_DIR / f"{tag}.json"
    if not p.exists():
        return None
    for _ in range(5):   # en Windows el bot puede tenerlo abierto justo en ese instante
        try:
            return json.loads(p.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            return None
        except PermissionError:
            time.sleep(0.1)
    return None


def read_gate(tag: str) -> dict | None:
    p = MODEL_DIR / f"{tag}.joblib"
    if not p.exists():
        return None
    import joblib
    try:
        b = joblib.load(p)
    except Exception:
        return None
    g = b.get("gate")
    if g is None:
        return None
    return {**g, "trained_at": b.get("trained_at"), "model_type": b.get("model_type")}


def explain_md(e: dict) -> str:
    from .explain import as_markdown
    return as_markdown(e)


def gate_reasons(gate: dict | None) -> str:
    """Por qué el modelo no pasó el filtro, en palabras ("" si pasó o no hay modelo)."""
    if not gate or gate.get("passed"):
        return ""
    if gate.get("reasons"):
        return "; ".join(gate["reasons"])
    # modelos entrenados antes de guardar el porqué: se muestran las condiciones que fallaron
    return "; ".join(k for k, ok in (gate.get("checks") or {}).items() if not ok)


def tail_log(tag: str, n: int = 80) -> str:
    p = LOG_DIR / f"{tag}.log"
    if not p.exists():
        return ""
    with open(p, encoding="utf-8", errors="replace") as fh:
        return "".join(fh.readlines()[-n:])


def archive_bot(tag: str) -> Path | None:
    """Quita un bot detenido de la lista: mueve su estado, lanzamiento y modelo a archivo/<tag>_<fecha>/.
    No borra nada ni toca el exchange; los logs se quedan en logs/."""
    if is_running(tag):
        raise RuntimeError("Ese bot está corriendo: detenlo primero.")
    st = read_state(tag) or {}
    if (st.get("position") or {}).get("qty"):
        raise RuntimeError("Ese bot tiene una posición registrada: ciérrala antes de quitarlo de la lista.")
    files = [STATE_DIR / f"{tag}.json", _launch_file(tag), MODEL_DIR / f"{tag}.joblib"]
    files = [f for f in files if f.exists()]
    if not files:
        return None
    dest = ARCHIVE_DIR / f"{tag}_{datetime.now():%Y%m%d_%H%M%S}"
    dest.mkdir(parents=True, exist_ok=True)
    for f in files:
        f.replace(dest / f.name)
    return dest


def reset_state(tag: str) -> Path | None:
    """Archiva el estado (no lo borra) para empezar de cero, p. ej. al cambiar de modo."""
    p = STATE_DIR / f"{tag}.json"
    if not p.exists():
        return None
    BACKUP_DIR.mkdir(exist_ok=True)
    dest = BACKUP_DIR / f"{tag}_state_{datetime.now():%Y%m%d_%H%M%S}.json"
    p.replace(dest)
    return dest


def _setup_args(capital=None, timeframe=None, decision=None, lev=None) -> list[str]:
    out = []
    if capital is not None:
        out += ["--capital", str(float(capital))]
    if timeframe:
        out += ["--velas", timeframe]
    if decision:
        out += ["--decide-cada", str(decision)]
    if lev is not None:
        out += ["--apalancamiento", str(int(lev))]
    return out


def run_backtest_cmd(symbol: str, download: bool = True, timeout: int = 900, market: str = "spot",
                     capital: float | None = None, timeframe: str | None = None, decision=None,
                     lev: int | None = None) -> str:
    out = []
    steps = (["download"] if download else []) + ["backtest"]
    for step in steps:
        cmd = [sys.executable, "main.py", step, "--symbol", symbol.upper(), "--market", market]
        cmd += _setup_args(capital, timeframe, decision, lev)
        res = subprocess.run(cmd,
                             cwd=str(ROOT), capture_output=True, text=True, timeout=timeout,
                             encoding="utf-8", errors="replace", env=_utf8_env())
        out.append(res.stdout + res.stderr)
        if res.returncode != 0:
            break
    return "\n".join(out)


def read_equity(tag: str, max_points: int | None = None) -> pd.DataFrame | None:
    """Curva de capital del backtest. max_points: la reduce (último valor de cada tramo) para graficar
    sin colgar el navegador: con decisiones cada 5 min o menos son cientos de miles de puntos."""
    p = DATA_DIR / f"{tag}_equity.csv"
    if not p.exists():
        return None
    eq = pd.read_csv(p, index_col=0, parse_dates=True)
    return downsample(eq, max_points) if max_points else eq


def downsample(df: pd.DataFrame, max_points: int = 1000) -> pd.DataFrame:
    if len(df) <= max_points:
        return df
    step = -(-len(df) // max_points)          # división hacia arriba
    out = df.iloc[::step]
    return out if out.index[-1] == df.index[-1] else pd.concat([out, df.iloc[[-1]]])


def read_trades(tag: str) -> pd.DataFrame | None:
    p = DATA_DIR / f"{tag}_trades.csv"
    return pd.read_csv(p) if p.exists() else None


# ---------------------------------------------------------------- compartir velas
CANDLE_RE = re.compile(r"^[a-z]+_[A-Z0-9]+-[A-Z0-9]+_\d+[mhdw](_fut)?(_rh|_r\d+[ms])?\.csv$")
CANDLE_COLS = ["timestamp", "open", "high", "low", "close", "volume"]


def candle_files() -> pd.DataFrame:
    """Velas descargadas (datos públicos de mercado), sin backtests ni escaneos."""
    rows = []
    for p in sorted(DATA_DIR.glob("*.csv")) if DATA_DIR.exists() else []:
        if not CANDLE_RE.match(p.name):
            continue
        parts = p.stem.split("_")
        rows.append({"archivo": p.name, "moneda": parts[1].replace("-", "/"), "velas": parts[2],
                     "mercado": "futuros" if "_fut" in p.name else "spot",
                     "MB": round(p.stat().st_size / 1e6, 1)})
    return pd.DataFrame(rows, columns=["archivo", "moneda", "velas", "mercado", "MB"])


def export_candles(names: list[str]) -> bytes:
    """ZIP con los archivos de velas elegidos (no lleva claves, modelos, estado ni operaciones)."""
    import io
    import zipfile
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for n in names:
            if CANDLE_RE.match(n) and (DATA_DIR / n).exists():
                z.write(DATA_DIR / n, arcname=n)
    return buf.getvalue()


def import_candles(data: bytes) -> list[str]:
    """Agrega velas de un ZIP exportado por otro bot. Solo acepta CSV de velas con las columnas correctas;
    si ya tienes ese archivo, junta las dos historias (sin duplicar velas)."""
    import io
    import zipfile
    out = []
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        for info in z.infolist():
            name = info.filename
            if info.is_dir():
                continue
            if "/" in name or "\\" in name or not CANDLE_RE.match(name):
                out.append(f"✘ {name}: no es un archivo de velas, se ignoró")
                continue
            try:
                new = pd.read_csv(z.open(info), parse_dates=["timestamp"], index_col="timestamp")
                if list(new.columns) != CANDLE_COLS[1:] or new.empty:
                    raise ValueError("columnas inesperadas")
                new = new.astype(float)
            except Exception as e:  # noqa: BLE001
                out.append(f"✘ {name}: no se pudo leer ({e})")
                continue
            dest = DATA_DIR / name
            before = 0
            if dest.exists():
                old = pd.read_csv(dest, parse_dates=["timestamp"], index_col="timestamp")
                before = len(old)
                new = pd.concat([old, new])
                new = new[~new.index.duplicated(keep="first")]
            new.sort_index().to_csv(dest)
            out.append(f"✔ {name}: {len(new) - before:+d} velas (total {len(new)})")
    return out


# ---------------------------------------------------------------- escáner
def run_scan_cmd(market: str, full: bool = False, timeout: int = 3600, capital: float | None = None,
                 timeframe: str | None = None, decision: str | None = None, lev: int | None = None) -> str:
    cmd = [sys.executable, "main.py", "scan", "--market", market] + (["--full"] if full else [])
    cmd += _setup_args(capital, timeframe, decision, lev)
    res = subprocess.run(cmd, cwd=str(ROOT), capture_output=True, text=True, timeout=timeout,
                         encoding="utf-8", errors="replace", env=_utf8_env())
    return res.stdout + res.stderr


def _scan_launch(market: str) -> Path:
    return STATE_DIR / f"scan_{market}.launch.json"


def scan_running(market: str) -> dict | None:
    """Escaneo en segundo plano de ese mercado: {'pid', 'inicio', 'completo', ...} o None."""
    f = _scan_launch(market)
    if not f.exists():
        return None
    try:
        info = json.loads(f.read_text(encoding="utf-8"))
        pid = info.get("pid")
        if pid and psutil.pid_exists(pid) and "scan" in " ".join(psutil.Process(pid).cmdline()):
            return info
    except (OSError, ValueError, psutil.Error):
        pass
    return None


def scan_progress(market: str) -> dict | None:
    p = DATA_DIR / f"scan_{market}.progress.json"
    try:
        return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None
    except (OSError, ValueError):
        return None


def start_scan(market: str, full: bool = False, capital: float | None = None, timeframe: str | None = None,
               decision: str | None = None, lev: int | None = None) -> int:
    """Lanza el escaneo en segundo plano (sin límite de tiempo); el panel solo muestra el avance."""
    if scan_running(market):
        raise RuntimeError("Ya hay un escaneo en curso para ese mercado.")
    cmd = [sys.executable, "main.py", "scan", "--market", market] + (["--full"] if full else [])
    cmd += _setup_args(capital, timeframe, decision, lev)
    LOG_DIR.mkdir(exist_ok=True)
    STATE_DIR.mkdir(exist_ok=True)
    log = open(LOG_DIR / f"scan_{market}.log", "w", encoding="utf-8")
    kw = {"creationflags": subprocess.CREATE_NO_WINDOW} if sys.platform == "win32" else {"start_new_session": True}
    proc = subprocess.Popen(cmd, cwd=str(ROOT), stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                            env=_utf8_env(), **kw)
    _scan_launch(market).write_text(json.dumps({
        "pid": proc.pid, "completo": full, "inicio": datetime.now().isoformat(timespec="seconds"),
        "velas": timeframe, "decide": decision, "apalancamiento": lev, "capital": capital}), encoding="utf-8")
    return proc.pid


def stop_scan(market: str) -> bool:
    info = scan_running(market)
    if not info:
        return False
    try:
        psutil.Process(info["pid"]).terminate()
    except psutil.Error:
        return False
    (DATA_DIR / f"scan_{market}.progress.json").unlink(missing_ok=True)
    return True


def scan_log_tail(market: str, n: int = 40) -> str:
    p = LOG_DIR / f"scan_{market}.log"
    return "\n".join(p.read_text(encoding="utf-8", errors="replace").splitlines()[-n:]) if p.exists() else ""


def read_scan(market: str) -> pd.DataFrame | None:
    p = DATA_DIR / f"scan_{market}.csv"
    return pd.read_csv(p) if p.exists() else None


def run_check_cmd(symbol: str, market: str, mode: str, timeout: int = 120) -> str:
    cmd = [sys.executable, "main.py", "check", "--symbol", symbol.upper(), "--market", market, "--mode", mode]
    res = subprocess.run(cmd, cwd=str(ROOT), capture_output=True, text=True, timeout=timeout,
                         encoding="utf-8", errors="replace", env=_utf8_env())
    out = res.stdout
    return out if "Resultado:" in out else out + res.stderr[-3000:]
