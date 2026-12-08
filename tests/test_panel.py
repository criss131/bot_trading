import json
import sys
import time

import pytest

from bot import panel_utils as pu

PANEL = pu.ROOT / "panel.py"


@pytest.fixture
def sandbox(tmp_path, monkeypatch):
    """Redirige config, estado, logs, modelos y backups a una carpeta temporal."""
    cfg_path = tmp_path / "config.yaml"
    cfg_path.write_text(pu.DEFAULT_CONFIG.read_text(encoding="utf-8"), encoding="utf-8")
    for name in ("STATE_DIR", "LOG_DIR", "MODEL_DIR", "DATA_DIR", "BACKUP_DIR", "ARCHIVE_DIR"):
        d = tmp_path / name.lower()
        d.mkdir()
        monkeypatch.setattr(pu, name, d)
    monkeypatch.setattr(pu, "CONFIG", cfg_path)
    monkeypatch.setattr(pu, "ROOT", tmp_path)
    return tmp_path


def test_save_preserves_comments_and_backs_up(sandbox):
    cfg = pu.read_config()
    pu.set_in(cfg, ("strategy", "enter_threshold"), 0.61)
    backup = pu.save_config(cfg)
    text = pu.CONFIG.read_text(encoding="utf-8")
    assert "enter_threshold: 0.61" in text
    assert "Configuración del bot de trading" in text          # los comentarios sobreviven
    assert backup.exists() and "enter_threshold: 0.52" in backup.read_text(encoding="utf-8")


def test_default_config_is_valid():
    errors, warnings = pu.validate(pu.read_config(pu.DEFAULT_CONFIG))
    assert errors == [] and warnings == []


def test_validate_catches_bad_values(sandbox):
    cfg = pu.read_config()
    cfg["strategy"]["exit_threshold"] = 0.9
    cfg["risk"]["risk_per_trade"] = 0.2
    cfg["auto"]["gate"]["min_auc"] = 0.5
    cfg["label"]["take_mult"] = 5
    errors, warnings = pu.validate(cfg)
    assert len(errors) == 2
    assert any("filtro de calidad" in w for w in warnings)
    assert any("no coinciden" in w for w in warnings)


def test_needs_retrain(sandbox):
    a = pu.read_config()
    b = pu.read_config()
    b["strategy"]["enter_threshold"] = 0.7
    assert not pu.needs_retrain(a, b)
    b["model"]["type"] = "logistic"
    assert pu.needs_retrain(a, b)


def test_list_bots_and_stop_files(sandbox):
    cfg = pu.read_config()
    tag = pu.tag_for(cfg, "sol/usdt")
    (pu.STATE_DIR / f"{tag}.json").write_text(json.dumps({
        "mode": "dry-run", "cash": 950.0, "status": "detenido",
        "position": {"qty": 1.0, "entry": 100, "stop": 95, "take": 110, "bars_held": 2},
        "trades": [{"pnl": 5.0}, {"pnl": -2.0}, {"pnl": None}]}), encoding="utf-8")
    (rows,) = pu.list_bots(cfg)
    assert rows["moneda"] == "SOL/USDT" and rows["en_posicion"] and rows["pnl"] == 3.0
    assert not rows["corriendo"]
    f = pu.request_stop("SOL/USDT", panic=True)
    assert f.name == "PANIC_SOL-USDT" and f.exists()
    dest = pu.reset_state(tag)
    assert dest.exists() and not (pu.STATE_DIR / f"{tag}.json").exists()


def test_env_status_never_returns_values(sandbox):
    (sandbox / ".env").write_text("LIVE_API_KEY=abc\nLIVE_API_SECRET=def\n", encoding="utf-8")
    st = pu.env_status()
    assert st["live_keys"] is True
    assert "abc" not in json.dumps(st) and "def" not in json.dumps(st)


def test_process_detection(sandbox, monkeypatch):
    """is_running / force_kill sobre un proceso real cuyo cmdline contiene main.py."""
    import subprocess
    script = sandbox / "main.py"
    script.write_text("import time\ntime.sleep(60)\n")
    proc = subprocess.Popen([sys.executable, str(script)])
    try:
        tag = "binance_TEST-USDT_1h"
        (pu.STATE_DIR / f"{tag}.launch.json").write_text(json.dumps({"pid": proc.pid}))
        time.sleep(0.3)
        assert pu.is_running(tag)
        assert pu.force_kill(tag)
        proc.wait(timeout=5)
        assert not pu.is_running(tag)
    finally:
        proc.kill()


def test_live_requires_confirmation(sandbox):
    with pytest.raises(RuntimeError):
        pu.start_bot(pu.read_config(), "SOL/USDT", "live", 50, live_confirmed=False)
    with pytest.raises(RuntimeError):   # modo práctica prohibido con dinero real
        pu.start_bot(pu.read_config(), "SOL/USDT", "live", 50, live_confirmed=True, ignore_gate=True)


# ---------------------------------------------------------------- interfaz
def test_panel_renders_and_saves(sandbox):
    from streamlit.testing.v1 import AppTest
    at = AppTest.from_file(str(PANEL), default_timeout=60)
    at.run()
    assert not at.exception, at.exception
    assert len(at.tabs) == 5
    slider = next(s for s in at.slider if s.key == "p_strategy.enter_threshold")
    slider.set_value(0.62)
    next(b for b in at.button if "Guardar" in b.label).click()
    at.run()
    assert not at.exception, at.exception
    assert any("Guardado" in s.value for s in at.success)
    assert pu.read_config()["strategy"]["enter_threshold"] == 0.62


def test_panel_rejects_invalid(sandbox):
    from streamlit.testing.v1 import AppTest
    at = AppTest.from_file(str(PANEL), default_timeout=60)
    at.run()
    next(s for s in at.slider if s.key == "p_strategy.exit_threshold").set_value(0.8)
    next(b for b in at.button if "Guardar" in b.label).click()
    at.run()
    assert at.error, "debería mostrar un error"
    assert pu.read_config()["strategy"]["exit_threshold"] == 0.0    # no se guardó


def test_futures_validation_and_names(sandbox):
    cfg = pu.read_config()
    cfg["futures"]["leverage"] = 9
    cfg["futures"]["margin_mode"] = "cross"
    errors, warnings = pu.validate(cfg)
    assert any("apalancamiento" in e.lower() for e in errors)
    assert any("cruzado" in w for w in warnings)
    cfg["futures"]["leverage"] = 8
    assert any("liquidación queda a ~12%" in w for w in pu.validate(cfg)[1])
    assert pu.tag_for(cfg, "sol/usdt", "futures", decision="cierre").endswith(f"_SOL-USDT_{cfg['timeframe']}_fut")
    assert pu.request_stop("SOL/USDT", market="futures").name == "STOP_SOL-USDT-FUT"
    a, b = pu.read_config(), pu.read_config()
    b["futures"]["allow_short"] = False
    assert pu.needs_retrain(a, b)


def test_scanner_tab_shows_results(sandbox):
    import pandas as pd
    from streamlit.testing.v1 import AppTest
    pd.DataFrame([
        {"moneda": "BTC/USDT", "factible": True, "motivo": "—", "volumen_24h": 9e8, "atr_%": 0.5,
         "spread_%": 0.01, "historia_dias": 2000, "ret_30d_%": 3.0, "escaneado": "2026-12-04T23:00+00:00",
         "filtro": "aprobado", "auc": 0.56, "sharpe": 1.1, "retorno_%": 12.0, "max_dd_%": -8.0, "lados": "long"},
        {"moneda": "TINY/USDT", "factible": False, "motivo": "poco volumen", "volumen_24h": 2e6, "atr_%": 1.0,
         "spread_%": 0.01, "historia_dias": 2000, "ret_30d_%": -3.0, "escaneado": "2026-12-04T23:00+00:00",
         "filtro": None, "auc": None, "sharpe": None, "retorno_%": None, "max_dd_%": None, "lados": None},
    ]).to_csv(pu.DATA_DIR / "scan_spot.csv", index=False)
    at = AppTest.from_file(str(PANEL), default_timeout=60)
    at.run()
    assert not at.exception, at.exception
    assert any("BTC/USDT" in s.value for s in at.success)
    assert any(sb.options == ["BTC/USDT"] for sb in at.selectbox)   # elegir moneda aprobada para practicar
    assert [sb.label for sb in at.selectbox][:2] == ["Velas", "Decide cada"]   # con qué se evalúa el escaneo


def test_porque_no_aprueba():
    from bot import panel_utils as pu
    assert pu.gate_reasons(None) == "" and pu.gate_reasons({"passed": True}) == ""
    assert "Sharpe" in pu.gate_reasons({"passed": False, "reasons": ["ganancia poco estable (Sharpe 0.31, mín. 0.5)"]})
    old = {"passed": False, "checks": {"Sharpe 0.31 >= 0.5": False, "Operaciones 300 >= 30": True}}
    assert pu.gate_reasons(old) == "Sharpe 0.31 >= 0.5"


def test_quitar_bots_detenidos_de_la_lista(sandbox):
    import json
    cfg = pu.read_config()
    old = pu.tag_for(cfg, "ADA/USDT", "futures")
    busy = pu.tag_for(cfg, "XRP/USDT", "futures")
    (pu.STATE_DIR / f"{old}.json").write_text(json.dumps({"status": "corriendo", "cash": 10}), encoding="utf-8")
    (pu.STATE_DIR / f"{old}.launch.json").write_text(json.dumps({"pid": 999999, "capital": 10}), encoding="utf-8")
    (pu.MODEL_DIR / f"{old}.joblib").write_bytes(b"x")
    (pu.STATE_DIR / f"{busy}.json").write_text(json.dumps({"position": {"qty": 1.0}}), encoding="utf-8")
    rows = {r["tag"]: r for r in pu.list_bots(cfg)}
    assert rows[old]["estado"] == "cerrado sin avisar"          # la ventana se cerró de golpe
    dest = pu.archive_bot(old)
    assert dest and {p.name for p in dest.iterdir()} == {f"{old}.json", f"{old}.launch.json", f"{old}.joblib"}
    with pytest.raises(RuntimeError):                            # con posición registrada no se toca
        pu.archive_bot(busy)
    assert [r["tag"] for r in pu.list_bots(cfg)] == [busy]


def test_curva_de_capital_reducida(sandbox):
    import numpy as np
    import pandas as pd
    idx = pd.date_range("2024-01-01", periods=300_000, freq="5min", tz="UTC")
    eq = pd.DataFrame({"equity": np.linspace(10, 20, len(idx)), "buy_hold": 10.0}, index=idx)
    eq.to_csv(pu.DATA_DIR / "t_equity.csv")
    small = pu.read_equity("t", max_points=800)
    assert len(small) <= 801 and small.index[-1] == eq.index[-1] and small.index[0] == eq.index[0]
    assert small["equity"].iloc[-1] == 20


def test_calculadora_de_take():
    import pandas as pd
    import importlib.util
    src = open("panel.py", encoding="utf-8").read()
    fn = src[src.index("def calc_rows"):src.index("def take_calculator")]
    ns = {"pd": pd}
    exec(fn, ns)
    rows = pd.DataFrame([{"Lado": "Largo", "Entrada": 100.0, "Take": 103.0, "Stop": 98.0, "Posición USDT": 50.0},
                         {"Lado": "Corto", "Entrada": 100.0, "Take": 90.0, "Stop": 101.0, "Posición USDT": 10.0},
                         {"Lado": "Largo", "Entrada": 100.0, "Take": 97.0, "Stop": 98.0, "Posición USDT": 10.0}])
    out = ns["calc_rows"](rows, fee_rate=0.001, capital=100.0)
    assert out.loc[0, "Ganancia si llega al take"].startswith("+1.40")     # 0.5 × 3 − 0.10 de costos
    assert out.loc[0, "Pérdida si salta el stop"].startswith("-1.10")
    assert out.loc[1, "Ganancia si llega al take"].startswith("+0.98")     # corto: 0.1 × 10 − 0.02
    assert "equivocado" in out.loc[2, "Aviso"]


def test_claves_desde_el_panel(sandbox, monkeypatch):
    import os
    k, s = "A" * 30 + "b1" * 17, "Z9" * 32
    assert pu.check_key_format(k, s) == []
    assert pu.check_key_format("abc", s) and pu.check_key_format(k + " ", s) and pu.check_key_format(k, k)
    monkeypatch.setenv("LIVE_API_KEY", "vieja")                     # el panel arrancó con claves viejas
    pu.save_keys("LIVE", k, s)
    text = (sandbox / ".env").read_text(encoding="utf-8")
    assert f"LIVE_API_KEY={k}" in text and f"LIVE_API_SECRET={s}" in text
    st = pu.env_status()
    assert st["live_keys"] and not st["demo_keys"] and not st["live_confirm"]
    assert "LIVE_API_KEY" not in pu._utf8_env()                     # el bot las lee frescas del .env
    pu.set_live_confirm(True)
    assert pu.env_status()["live_confirm"]
    pu.delete_keys("LIVE")
    assert not pu.env_status()["live_keys"] and os.environ.get("LIVE_API_KEY") is None


def test_pestana_conexion_guarda(sandbox):
    from streamlit.testing.v1 import AppTest
    at = AppTest.from_file(str(PANEL), default_timeout=60).run()
    k, s = "K" * 64, "S" * 64
    ti = [t for t in at.text_input if t.label in ("API Key", "Secret Key")]
    ti[0].set_value(k); ti[1].set_value(s)
    next(c for c in at.checkbox if "retiros" in c.label).check()
    next(b for b in at.button if "Guardar en este PC" in b.label).click()
    at.run()
    assert not at.exception, at.exception
    assert any("guardadas" in x.value for x in at.success)
    assert f"LIVE_API_KEY={k}" in (sandbox / ".env").read_text(encoding="utf-8")
    assert k not in str([m.value for m in at.markdown])              # nunca se muestran


def test_compartir_velas(sandbox, tmp_path):
    import io
    import zipfile
    import pandas as pd
    idx = pd.date_range("2025-01-01", periods=10, freq="h", tz="UTC").rename("timestamp")
    df = pd.DataFrame({"open": 1.0, "high": 2.0, "low": 0.5, "close": 1.5, "volume": 10.0}, index=idx)
    df.to_csv(pu.DATA_DIR / "binance_ETH-USDT_4h_fut_rh.csv")
    pd.DataFrame({"x": [1]}).to_csv(pu.DATA_DIR / "binance_ETH-USDT_4h_fut_rh_equity.csv")   # no es de velas
    files = pu.candle_files()
    assert files["archivo"].tolist() == ["binance_ETH-USDT_4h_fut_rh.csv"]
    blob = pu.export_candles(files["archivo"].tolist() + ["../../.env"])
    assert zipfile.ZipFile(io.BytesIO(blob)).namelist() == ["binance_ETH-USDT_4h_fut_rh.csv"]
    # el amigo tiene una parte más nueva: se juntan sin duplicar
    df2 = df.copy(); df2.index = df2.index + pd.Timedelta(hours=5)
    df2.to_csv(pu.DATA_DIR / "binance_ETH-USDT_4h_fut_rh.csv")
    bad = io.BytesIO()
    with zipfile.ZipFile(bad, "w") as z:
        z.writestr("binance_ETH-USDT_4h_fut_rh.csv", (pu.DATA_DIR / "binance_ETH-USDT_4h_fut_rh.csv").read_text()
                   if False else df.to_csv())
        z.writestr("../evil.py", "print('x')")
        z.writestr("modelo.joblib", b"x")
    res = pu.import_candles(bad.getvalue())
    assert res[0].startswith("✔") and "total 15" in res[0]
    assert all(r.startswith("✘") for r in res[1:]) and not (pu.DATA_DIR.parent / "evil.py").exists()


def test_escaneo_en_segundo_plano(sandbox):
    import time
    (sandbox / "main.py").write_text("import time\ntime.sleep(30)\n")
    pid = pu.start_scan("futures", full=True, capital=20, timeframe="4h", decision="1h", lev=2)
    time.sleep(0.5)
    info = pu.scan_running("futures")
    assert info and info["pid"] == pid and info["completo"]
    assert pu.list_bots(pu.read_config()) == []          # un escaneo no aparece como bot
    import pytest as _p
    with _p.raises(RuntimeError):
        pu.start_scan("futures")                       # no deja lanzar dos a la vez
    assert pu.stop_scan("futures")
    for _ in range(30):
        if not pu.scan_running("futures"):
            break
        time.sleep(0.1)
    assert not pu.scan_running("futures")


def test_actualizaciones_en_el_panel(sandbox, monkeypatch):
    from streamlit.testing.v1 import AppTest
    info = {"local": "1.1.3", "remote": "1.2.0", "newer": True, "message": "v1.2.0: alertas", "repo": "a/b",
            "date": "2026-12-07T10:00:00Z", "git": False}
    monkeypatch.setattr(pu, "check_update", lambda timeout=15: info)
    monkeypatch.setattr(pu, "run_update_cmd", lambda timeout=900: (0, "Listo"))
    import streamlit
    streamlit.cache_data.clear()                                          # la cabecera cachea la consulta
    at = AppTest.from_file(str(PANEL), default_timeout=60).run()
    assert not at.exception, at.exception
    assert "1.2.0 disponible" in str([m.value for m in at.markdown])     # aviso en la cabecera
    next(b for b in at.button if "Buscar actualización" in b.label).click()
    at.run()
    assert any("1.2.0" in x.value for x in at.success)
    next(b for b in at.button if "Actualizar ahora" in b.label).click()
    at.run()
    assert not at.exception, at.exception
    assert any("Actualizado" in x.value for x in at.success)
    tok = next(t for t in at.text_input if t.label == "Clave de actualización")
    tok.set_value("github_pat_abc")
    next(b for b in at.button if "Guardar clave" in b.label).click()
    at.run()
    assert "UPDATE_TOKEN=github_pat_abc" in (sandbox / ".env").read_text(encoding="utf-8")
    assert pu.has_update_token() and "github_pat_abc" not in str([m.value for m in at.markdown])
