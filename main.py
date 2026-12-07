"""Bot de trading cripto con ML.

Uso rápido (todo automático para la moneda que elijas):
  python main.py auto --symbol SOL/USDT                         # dry-run
  python main.py auto --symbol SOL/USDT --mode testnet
  python main.py auto --symbol SOL/USDT --mode live --live --capital 50

Prueba de conexión (solo lectura, no opera):
  python main.py check --symbol DOGE/USDT --market futures --mode live

Escáner (¿qué monedas son factibles hoy?):
  python main.py scan --market futures          # rápido: condiciones de mercado
  python main.py scan --market spot --full      # completo: además evalúa el modelo

Pasos sueltos:
  python main.py download --symbol ETH/USDT   # baja/actualiza velas
  python main.py backtest --symbol ETH/USDT   # walk-forward + backtest fuera de muestra
  python main.py train    --symbol ETH/USDT   # evalúa (filtro de calidad) y entrena
  python main.py run      --symbol ETH/USDT   # opera con el modelo ya entrenado
"""
from __future__ import annotations

import argparse
import copy
import os
import sys
from pathlib import Path

import pandas as pd

from bot.config import ROOT, leverage, load_config, setup_logging

LIVE_PHRASE = "SI_ENTIENDO_EL_RIESGO"


def cmd_download(cfg, args):
    from bot.data import download
    download(cfg)


def cmd_backtest(cfg, args):
    from bot.auto import evaluate
    from bot.backtest import format_report
    from bot.config import leverage
    from bot.data import load

    df = load(cfg)
    gate, res = evaluate(df, cfg, return_result=True)
    mk = cfg["market"] + (f" {leverage(cfg):g}x" if cfg["market"] == "futures" else "")
    print(f"\n=== Backtest fuera de muestra {cfg['symbol']} ({mk}, modelo: {cfg['model']['type']}) ===")
    print(format_report(res["metrics"]))
    print("\nFiltro de calidad: " + ("APROBADO" if gate["passed"] else "NO APROBADO"))
    print("\n".join(f"  {'✔' if ok else '✘'} {k}" for k, ok in gate["checks"].items()))
    base = Path(cfg["paths"]["model_path"]).stem
    if gate.get("explicacion"):
        from bot.explain import as_markdown, as_text
        print("\n=== En palabras ===\n" + as_text(gate["explicacion"]))
        (Path(cfg["paths"]["data_dir"]) / f"{base}_explicacion.md").write_text(
            as_markdown(gate["explicacion"]), encoding="utf-8")
    out = Path(cfg["paths"]["data_dir"]) / f"{base}_trades.csv"
    res["trades"].to_csv(out, index=False)
    res["equity"].to_frame().join(res["buy_hold"].rename("buy_hold")).to_csv(
        Path(cfg["paths"]["data_dir"]) / f"{base}_equity.csv")
    print(f"\nOperaciones guardadas en {out}")


def cmd_canales(cfg, args):
    """Backtest de la estrategia de multicanales (método del video), sin modelo de ML."""
    from bot.channels import CTX_FACTOR, report
    from bot.data import download, load

    c = copy.deepcopy(cfg)
    c["timeframe"] = args.timeframe or cfg["timeframe"]
    c["strategy"]["hourly_decisions"] = False
    c["strategy"]["decide_every"] = "cierre"
    if args.days:
        c["history_days"] = args.days
    factor = args.ctx_factor or CTX_FACTOR.get(c["timeframe"], 3)
    if not args.no_download:
        download(c)
    df = load(c)
    df = df[df.index >= df.index[-1] - pd.Timedelta(days=c["history_days"])]
    ctx_min = pd.Series(df.index).diff().median() * factor
    print(f"\n=== Multicanales {c['symbol']} ({c['market']}) — canal en {c['timeframe']}, "
          f"línea de contexto en velas de {ctx_min}, {len(df)} velas "
          f"({df.index[0]:%Y-%m-%d} a {df.index[-1]:%Y-%m-%d}), capital {c['dry_run']['starting_quote']:g} USDT ===")
    report(df, c, factor)


def cmd_comparar(cfg, args):
    """Compara cada cuánto decidir (velas de 4h) en varias monedas. No opera."""
    from bot.compare import compare
    import contextlib

    symbols = args.monedas or [cfg["symbol"]]
    out = ROOT / "logs" / "comparar_decision.txt"
    out.parent.mkdir(exist_ok=True)

    class Tee:   # muestra en pantalla y guarda una copia en logs/comparar_decision.txt
        def __init__(self, *streams):
            self.streams = streams

        def write(self, s):
            for st in self.streams:
                st.write(s)
                st.flush()

        def flush(self):
            pass

    with open(out, "w", encoding="utf-8") as fh, contextlib.redirect_stdout(Tee(sys.stdout, fh)):
        compare(args.config, symbols, args.decisiones, capital=args.capital, market=args.market or cfg["market"],
                timeframe=cfg["timeframe"])
    print(f"\nResultados guardados en {out}")


def cmd_train(cfg, args):
    from bot.auto import fit_and_save
    from bot.data import load
    fit_and_save(load(cfg), cfg)


def cmd_scan(cfg, args):
    from bot.scanner import format_scan, full_scan, quick_scan, scan_file

    import json as _json
    from datetime import datetime, timezone

    from bot.config import decision_seconds, seconds_label

    market = args.market or cfg["market"]
    out = scan_file(cfg, market)
    prog = out.with_suffix(".progress.json")
    sec = decision_seconds(cfg)
    started = datetime.now(timezone.utc).isoformat(timespec="seconds")

    def tag_setup(d):
        d = d.copy()
        d["velas"], d["decide"] = cfg["timeframe"], (seconds_label(sec) if sec else "cierre")
        d["capital"] = float(cfg["live"]["max_capital_quote"])   # con qué se evaluó (para comparar con el bot)
        d["apalancamiento"] = leverage(cfg) if market == "futures" else 1
        return d

    def progress(d, done, total, coin):
        """Guarda lo ya evaluado y el avance: el panel lo muestra y, si se corta, no se pierde."""
        tag_setup(d).assign(parcial=f"{done}/{total}" if done < total else None).to_csv(out, index=False)
        prog.write_text(_json.dumps({"hechas": done, "total": total, "moneda": coin, "inicio": started,
                                     "actualizado": datetime.now(timezone.utc).isoformat(timespec="seconds")}),
                        encoding="utf-8")

    prog.write_text(_json.dumps({"hechas": 0, "total": 0, "moneda": None, "inicio": started, "fase": "rápido"}),
                    encoding="utf-8")
    df = quick_scan(cfg, market)
    if df.empty:
        prog.unlink(missing_ok=True)
        sys.exit("No se encontraron monedas para escanear.")
    if args.full:
        df = full_scan(cfg, df, market, on_progress=progress)
    df = tag_setup(df)
    df.to_csv(out, index=False)
    prog.unlink(missing_ok=True)
    n = int(df["factible"].sum())
    print(f"\n=== Escáner {market} ({'completo' if args.full else 'rápido'}) — {n} de {len(df)} factibles ===")
    print(format_scan(df))
    if args.full:
        ok = df.loc[df["filtro"] == "aprobado", "moneda"].tolist()
        print("\nCon ventaja del modelo (filtro aprobado): " + (", ".join(ok) if ok else "ninguna hoy"))
    print(f"\nGuardado en {out}")


def cmd_check(cfg, args):
    """Prueba de conexión de SOLO LECTURA: no abre, no cierra ni modifica nada."""
    import ccxt
    from bot.broker import make_broker

    mode = args.mode or "live"
    if mode == "dry-run":
        sys.exit("La prueba de conexión es para testnet o live.")
    print(f"\nProbando conexión: {cfg['exchange']} ({cfg.get('api_domain', 'binance.com')}) · "
          f"{cfg['market']} · {mode} · {cfg['symbol']}\n")
    ok = True
    try:
        b = make_broker(cfg, mode)
        ex = b.ex
        free = b.quote_free()
        print(f"  ✔ API key válida. Saldo libre en {'futuros USDⓈ-M' if cfg['market'] == 'futures' else 'spot'}: "
              f"{free:.2f} {b.quote}")
        if free < cfg["live"]["max_capital_quote"]:
            print(f"  ⚠ El saldo ({free:.2f}) es menor que el capital del bot ({cfg['live']['max_capital_quote']}).")
        price = b.last_price()
        print(f"  ✔ Precio de {cfg['symbol']}: {price}")
        if hasattr(b, "min_cost"):
            mc = b.min_cost(price)
            budget = cfg["live"]["max_capital_quote"] * cfg["risk"]["max_position_pct"] * (
                cfg["futures"]["leverage"] if cfg["market"] == "futures" else 1)
            fits = mc <= budget
            print(f"  {'✔' if fits else '✘'} Orden mínima: {mc:.2f} {b.quote}"
                  + ("" if fits else f" — no cabe en tu capital ({budget:.2f}). Usa otra moneda o más capital."))
            ok &= fits
        if cfg["market"] == "futures":
            try:
                hedged = ex.fetch_position_mode(b.symbol).get("hedged")
                print(f"  {'✘' if hedged else '✔'} Modo de posición: "
                      f"{'COBERTURA (Hedge): cámbialo a One-way' if hedged else 'One-way'}")
                ok &= not hedged
            except ccxt.NotSupported:
                pass
            pos = b.position_contracts()
            print(f"  {'⚠' if pos else '✔'} Posición abierta en {cfg['symbol']}: {pos}")
        if mode == "live" and cfg["exchange"].startswith("binance"):
            try:
                r = ex.sapiGetAccountApiRestrictions()
                if str(r.get("enableWithdrawals")).lower() == "true":
                    print("  ✘ ¡La API key tiene RETIROS habilitados! Desactívalos en Gestión de API.")
                    ok = False
                else:
                    print("  ✔ Retiros deshabilitados en la API key")
                if cfg["market"] == "futures" and str(r.get("enableFutures")).lower() != "true":
                    print("  ✘ La API key no tiene permiso de Futuros.")
                    ok = False
                print(f"  {'✔' if str(r.get('ipRestrict')).lower() == 'true' else '⚠'} Restricción por IP: "
                      f"{'sí' if str(r.get('ipRestrict')).lower() == 'true' else 'no (recomendado activarla)'}")
            except Exception as e:
                print(f"  ⚠ No se pudieron leer los permisos de la key ({type(e).__name__}).")
    except ccxt.AuthenticationError as e:
        ok = False
        print(f"  ✘ La API key no funciona con {cfg.get('api_domain', 'binance.com')}: {e}")
        print("    Si tu cuenta es de binance.bh, cambia 'api_domain' a binance.bh (Parámetros → General) "
              "y vuelve a probar. Revisa también que la key tenga permiso de Futuros y tu IP autorizada.")
    except ccxt.NetworkError as e:
        ok = False
        print(f"  ✘ No se pudo conectar con la API ({cfg.get('api_domain', 'binance.com')}): {e}")
    except SystemExit as e:
        ok = False
        print(f"  ✘ {e}")
    print("\nResultado: " + ("TODO LISTO para operar" if ok else "hay problemas que resolver antes de operar"))


def check_mode(cfg, args) -> str:
    mode = args.mode or cfg["mode"]
    if mode == "live":
        if not args.live or os.getenv("LIVE_TRADING_CONFIRM") != LIVE_PHRASE:
            sys.exit("Modo live bloqueado. Necesitas el flag --live y "
                     f"LIVE_TRADING_CONFIRM={LIVE_PHRASE} en .env (lee el README).")
        if args.ignore_gate:
            sys.exit("--ignore-gate no está permitido en modo live.")
        from bot.config import leverage
        extra = (f" | FUTUROS {leverage(cfg):g}x" + (" con cortos" if cfg["futures"]["allow_short"] else "")
                 if cfg["market"] == "futures" else "")
        print(f"\n*** MODO LIVE {cfg['symbol']}: dinero real. Tope de capital: "
              f"{cfg['live']['max_capital_quote']} {cfg['symbol'].split('/')[1]}{extra} ***\n")
    return mode


def cmd_run(cfg, args):
    from bot.live import Bot
    Bot(cfg, check_mode(cfg, args), ignore_gate=args.ignore_gate).run()


def cmd_auto(cfg, args):
    """Valida la moneda, aprende (si hace falta), opera y se reentrena solo."""
    from bot.auto import check_symbol, learn
    from bot.live import Bot
    from bot.model import load_bundle

    mode = check_mode(cfg, args)
    check_symbol(cfg)
    path = Path(cfg["paths"]["model_path"])
    need = True
    if path.exists():
        b = load_bundle(str(path))
        age = pd.Timestamp.now(tz="UTC") - pd.Timestamp(b["trained_at"])
        from bot.features import volatility_cfg
        need = ("gate" not in b or age > pd.Timedelta(hours=cfg["auto"]["retrain_every_hours"])
                or b.get("volatility", volatility_cfg({})) != volatility_cfg(cfg)   # cambió la opción GARCH
                or (cfg.get("market") == "futures" and b.get("leverage", 2) != leverage(cfg)))  # otro apalancamiento
    if need:
        learn(cfg)
    Bot(cfg, mode, auto=True, ignore_gate=args.ignore_gate).run()


def force_utf8() -> None:
    """En Windows, cuando la salida va a un archivo o al panel, Python usa cp1252 y no puede
    escribir símbolos como ⚠ ✔ ✘ →. Se fuerza UTF-8 para que nunca falle por eso."""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass


def main():
    force_utf8()
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--config", default="config.yaml")
    common.add_argument("--symbol", help="par a operar, p. ej. SOL/USDT (por defecto el de config.yaml)")
    common.add_argument("--capital", type=float, help="tope de USDT para este bot (live.max_capital_quote)")
    common.add_argument("--decide-cada", dest="decide_cada",
                        help="cada cuánto decide este bot: 15s, 30s, 1m, 5m, 15m, 1h... o 'cierre' "
                             "(un número solo = minutos). Por defecto config.yaml")
    common.add_argument("--apalancamiento", type=int, choices=range(1, 9), metavar="1-8",
                        help="apalancamiento de este bot en futuros (por defecto config.yaml)")
    common.add_argument("--velas", help="velas de este bot: 15m, 30m, 1h, 2h, 4h, 6h, 12h, 1d "
                                        "(por defecto config.yaml)")
    common.add_argument("--market", choices=["spot", "futures"],
                        help="spot (sin apalancamiento) o futures (perpetuos con apalancamiento y cortos)")

    trading = argparse.ArgumentParser(add_help=False)
    trading.add_argument("--mode", choices=["dry-run", "testnet", "live"])
    trading.add_argument("--live", action="store_true", help="confirmación explícita para dinero real")
    trading.add_argument("--ignore-gate", action="store_true",
                         help="opera aunque el modelo no pase el filtro de calidad (solo dry-run/testnet)")

    ap = argparse.ArgumentParser(description="Bot de trading cripto con ML")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("download", "backtest", "train"):
        sub.add_parser(name, parents=[common])
    sc = sub.add_parser("scan", parents=[common])
    sc.add_argument("--full", action="store_true", help="además evalúa el modelo en las factibles (tarda más)")
    ck = sub.add_parser("check", parents=[common])
    ck.add_argument("--mode", choices=["testnet", "live"], default="live")
    cn = sub.add_parser("canales", parents=[common], help="backtest del método de multicanales")
    cn.add_argument("--timeframe", help="temporalidad del canal: 5m, 15m, 1h, 4h (por defecto la de config)")
    cn.add_argument("--days", type=int, help="días de historia a usar/descargar")
    cn.add_argument("--ctx-factor", type=int, help="velas de la temporalidad alta = factor × baja")
    cn.add_argument("--no-download", action="store_true", help="no descargar, usar los datos ya guardados")
    cp = sub.add_parser("comparar", parents=[common], help="compara cada cuánto decidir con velas de 4h")
    cp.add_argument("--monedas", nargs="+", help="p. ej. DOGE/USDT ENA/USDT LINK/USDT")
    cp.add_argument("--decisiones", nargs="+", default=["cierre", "1h", "30m", "5m"],
                    help="cada cuánto decidir: cierre, 1h, 30m, 5m, 15s... (un número solo = minutos)")
    sub.add_parser("run", parents=[common, trading])
    sub.add_parser("auto", parents=[common, trading])
    args = ap.parse_args()

    cfg = load_config(args.config, symbol=args.symbol, capital=args.capital, market=args.market,
                      decision=getattr(args, "decide_cada", None), timeframe=getattr(args, "velas", None),
                      lev=getattr(args, "apalancamiento", None))
    log = setup_logging(cfg["paths"]["log_path"])
    try:
        {"download": cmd_download, "backtest": cmd_backtest, "train": cmd_train, "scan": cmd_scan,
         "check": cmd_check, "canales": cmd_canales, "comparar": cmd_comparar,
         "run": cmd_run, "auto": cmd_auto}[args.cmd](cfg, args)
    except SystemExit as e:
        if e.code not in (None, 0):
            log.error("%s", e.code)  # que el motivo quede también en el log (lo muestra el panel)
        raise
    except Exception:
        log.exception("Error inesperado")
        raise
    finally:
        if os.getenv("BOT_PAUSE_ON_EXIT") == "1" and args.cmd in ("run", "auto"):
            input("\nEl bot terminó. Presiona Enter para cerrar esta ventana...")


if __name__ == "__main__":
    main()
