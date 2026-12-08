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


class _Resp:
    def __init__(self, status=200, text="", data=None, content=b""):
        self.status_code, self.text, self._data, self.content = status, text, data, content

    def json(self):
        return self._data


def _fake_github(up, monkeypatch, remote="9.9.9", zip_bytes=b"", status=200):
    calls = []

    def get(url, headers=None, timeout=None):
        calls.append((url, headers))
        if status != 200:
            return _Resp(status)
        if "/contents/VERSION" in url:
            return _Resp(text=f"{remote}\n2026-12-07\n")
        if "/commits/" in url:
            return _Resp(data={"commit": {"message": "v9.9.9: mejoras", "committer": {"date": "2026-12-07T10:00:00Z"}}})
        if "/zipball/" in url:
            return _Resp(content=zip_bytes)
        return _Resp(404)

    import requests
    monkeypatch.setattr(requests, "get", get)
    return calls


def _install(tmp_path, token=None):
    inst = tmp_path / "BotTrading"
    (inst / "bot").mkdir(parents=True)
    (inst / "main.py").write_text("viejo")
    (inst / "VERSION").write_text("1.1.3\n")
    (inst / ".env").write_text("LIVE_API_KEY=secreta\n" + (f"UPDATE_TOKEN={token}\n" if token else ""))
    (inst / "config.yaml").write_text("updates:\n  repo: alguien/otro_repo\n  branch: main\n")
    return inst


def test_version_compare():
    up = _load("actualizar")
    assert up.vtuple("1.10.0") > up.vtuple("1.9.9") > up.vtuple("1.1.3") and up.vtuple("v2") > up.vtuple("1.9")


def test_check_github_reports_new_version_and_uses_token(tmp_path, monkeypatch):
    up = _load("actualizar")
    inst = _install(tmp_path, token="github_pat_x")
    monkeypatch.setattr(up, "ROOT", inst)
    calls = _fake_github(up, monkeypatch)
    info = up.check_github()
    assert info["newer"] and info["remote"] == "9.9.9" and info["local"] == "1.1.3" and "mejoras" in info["message"]
    assert all("/repos/alguien/otro_repo/" in u for u, _ in calls)          # repo de config.yaml
    assert calls[0][1]["Authorization"] == "Bearer github_pat_x"


def test_private_repo_without_token_explains(tmp_path, monkeypatch):
    up = _load("actualizar")
    inst = _install(tmp_path)
    monkeypatch.setattr(up, "ROOT", inst)
    _fake_github(up, monkeypatch, status=404)
    try:
        up.check_github()
        raise AssertionError("debía fallar")
    except up.UpdateError as e:
        assert "privado" in str(e)


def test_update_github_applies_zipball_and_keeps_user_files(tmp_path, monkeypatch):
    import io
    up = _load("actualizar")
    inst = _install(tmp_path)
    monkeypatch.setattr(up, "ROOT", inst)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:                       # GitHub mete todo en una carpeta usuario-repo-sha/
        z.writestr("alguien-otro_repo-abc123/main.py", "nuevo")
        z.writestr("alguien-otro_repo-abc123/VERSION", "9.9.9\n")
        z.writestr("alguien-otro_repo-abc123/bot/x.py", "nuevo")
    _fake_github(up, monkeypatch, zip_bytes=buf.getvalue())
    monkeypatch.setattr(up, "running_bots", lambda: [])
    assert up.main(["actualizar.py", "--github"]) == 0
    assert (inst / "main.py").read_text() == "nuevo" and (inst / "bot" / "x.py").read_text() == "nuevo"
    assert (inst / "VERSION").read_text().startswith("9.9.9")
    assert "secreta" in (inst / ".env").read_text() and "otro_repo" in (inst / "config.yaml").read_text()


def test_update_github_refuses_with_running_bots(tmp_path, monkeypatch):
    up = _load("actualizar")
    inst = _install(tmp_path)
    monkeypatch.setattr(up, "ROOT", inst)
    _fake_github(up, monkeypatch, zip_bytes=b"")
    monkeypatch.setattr(up, "running_bots", lambda: ["BTC-USDT"])
    monkeypatch.setattr(up, "download_github", lambda: (_ for _ in ()).throw(AssertionError("no debía descargar")))
    assert up.update_github() == 1
