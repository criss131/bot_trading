"""Actualizar desde un ZIP no toca claves, configuración, velas ni modelos."""
import importlib.util
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _load(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / f"{name}.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def test_actualizar_conserva_lo_del_usuario(tmp_path, monkeypatch):
    up = _load("actualizar")
    inst = tmp_path / "BotTrading"
    (inst / "bot").mkdir(parents=True)
    (inst / "data").mkdir(); (inst / "models").mkdir(); (inst / "state").mkdir()
    (inst / ".env").write_text("LIVE_API_KEY=secreta\n")
    (inst / "config.yaml").write_text("timeframe: 4h  # mío\nstrategy:\n  enter_threshold: 0.6\n")
    (inst / "data" / "velas.csv").write_text("mis velas")
    (inst / "models" / "m.joblib").write_bytes(b"entrenado")
    (inst / "bot" / "x.py").write_text("viejo")
    (inst / "main.py").write_text("viejo")
    (inst / "VERSION").write_text("1.0.0\n")
    zp = tmp_path / "BotTrading_1.1.0.zip"
    with zipfile.ZipFile(zp, "w") as z:
        z.writestr("BotTrading/main.py", "nuevo")
        z.writestr("BotTrading/bot/x.py", "nuevo")
        z.writestr("BotTrading/VERSION", "1.1.0\n")
        z.writestr("BotTrading/config.yaml", "timeframe: 1h\n")             # no debe pisar el del usuario
        z.writestr("BotTrading/.env", "LIVE_API_KEY=otra\n")
        z.writestr("BotTrading/data/velas.csv", "otras")
        z.writestr("BotTrading/models/m.joblib", "otro")
        z.writestr("BotTrading/../fuera.txt", "x")
        z.writestr("BotTrading/config.default.yaml",
                   "timeframe: 4h\nstrategy:\n  enter_threshold: 0.52\n  nueva_opcion: 3\nnueva_seccion:\n  a: 1\n")
    monkeypatch.setattr(up, "ROOT", inst)
    assert up.main(["x", str(zp)]) == 0
    assert (inst / "main.py").read_text() == "nuevo" and (inst / "bot" / "x.py").read_text() == "nuevo"
    assert (inst / ".env").read_text() == "LIVE_API_KEY=secreta\n"
    assert (inst / "data" / "velas.csv").read_text() == "mis velas"
    assert (inst / "models" / "m.joblib").read_bytes() == b"entrenado"
    cfg = (inst / "config.yaml").read_text()
    assert "enter_threshold: 0.6" in cfg and "# mío" in cfg and "nueva_opcion: 3" in cfg and "nueva_seccion" in cfg
    assert not (tmp_path / "fuera.txt").exists()
    assert list((inst / "backups").glob("codigo_*.zip"))


def test_no_actualiza_con_bots_corriendo(tmp_path, monkeypatch):
    up = _load("actualizar")
    (tmp_path / "main.py").write_text("x")
    zp = tmp_path / "BotTrading_9.zip"
    with zipfile.ZipFile(zp, "w") as z:
        z.writestr("BotTrading/main.py", "nuevo")
    monkeypatch.setattr(up, "ROOT", tmp_path)
    monkeypatch.setattr(up, "running_bots", lambda: ["binance_ENA-USDT_4h_fut_r5m"])
    assert up.main(["x", str(zp)]) == 1 and (tmp_path / "main.py").read_text() == "x"


def test_empaquetar_sin_datos_personales(tmp_path):
    pk = _load("empaquetar")
    out = pk.build(tmp_path)
    names = zipfile.ZipFile(out).namelist()
    assert "BotTrading/main.py" in names and "BotTrading/actualizar.bat" in names
    assert "BotTrading/LEEME PRIMERO.txt" in names and "BotTrading/bot/live.py" in names
    assert not any(n.endswith((".env", "/config.yaml", ".joblib")) or "/data/" in n or "/tests/" in n for n in names)
