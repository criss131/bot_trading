"""Lanzador de escritorio del panel (sin ventana de consola).

- Arranca el servidor del panel en segundo plano (si no está ya corriendo).
- Abre el panel en una ventana propia tipo app (Edge o Chrome en modo --app).
- Al cerrar esa ventana apaga el servidor del panel. Los bots que iniciaste
  siguen corriendo en sus propias ventanas.
"""
from __future__ import annotations

import os
import subprocess
import sys
import time
import urllib.request
import webbrowser
from pathlib import Path

ROOT = Path(__file__).resolve().parent
PORT = 8501
URL = f"http://localhost:{PORT}"
PROFILE = ROOT / ".panel_browser"   # perfil propio: la ventana del panel no se mezcla con tu navegador
TITLE = "Bot de Trading"
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def message(text: str, error: bool = False) -> None:
    if os.name == "nt":
        import ctypes
        ctypes.windll.user32.MessageBoxW(0, text, TITLE, 0x10 if error else 0x40)
    else:
        print(text, file=sys.stderr)


def server_up() -> bool:
    try:
        with urllib.request.urlopen(f"{URL}/_stcore/health", timeout=1) as r:
            return r.status == 200
    except Exception:
        return False


def venv_python() -> Path:
    win = ROOT / ".venv" / "Scripts" / "python.exe"
    return win if os.name == "nt" else ROOT / ".venv" / "bin" / "python"


def find_browser() -> str | None:
    env = os.environ.get
    candidates = [
        Path(env("ProgramFiles(x86)", "")) / "Microsoft/Edge/Application/msedge.exe",
        Path(env("ProgramFiles", "")) / "Microsoft/Edge/Application/msedge.exe",
        Path(env("LOCALAPPDATA", "")) / "Microsoft/Edge/Application/msedge.exe",
        Path(env("ProgramFiles", "")) / "Google/Chrome/Application/chrome.exe",
        Path(env("ProgramFiles(x86)", "")) / "Google/Chrome/Application/chrome.exe",
        Path(env("LOCALAPPDATA", "")) / "Google/Chrome/Application/chrome.exe",
    ]
    for c in candidates:
        if str(c).strip("/\\") and c.is_file():
            return str(c)
    return None


def app_window_open() -> bool:
    """¿Sigue abierta alguna ventana que use el perfil del panel?"""
    import psutil
    needle = str(PROFILE).lower()
    for p in psutil.process_iter(["cmdline"]):
        try:
            if needle in " ".join(p.info["cmdline"] or []).lower():
                return True
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
    return False


def start_server() -> subprocess.Popen | None:
    py = venv_python()
    if not py.exists():
        message("No encuentro el entorno del bot (.venv).\n\n"
                "Ejecuta primero instalar.bat en la carpeta del bot.", error=True)
        return None
    (ROOT / "logs").mkdir(exist_ok=True)
    log = open(ROOT / "logs" / "panel.log", "a", encoding="utf-8")
    proc = subprocess.Popen([str(py), "-m", "streamlit", "run", "panel.py"], cwd=str(ROOT),
                            stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                            creationflags=NO_WINDOW)
    for _ in range(180):  # hasta 90 s
        if server_up():
            return proc
        if proc.poll() is not None:
            break
        time.sleep(0.5)
    tail = ""
    try:
        tail = (ROOT / "logs" / "panel.log").read_text(encoding="utf-8", errors="replace")[-1500:]
    except OSError:
        pass
    proc.kill()
    message("El panel no pudo arrancar.\n\nÚltimas líneas de logs\\panel.log:\n\n" + tail, error=True)
    return None


def main() -> None:
    started = None
    if not server_up():
        started = start_server()
        if started is None:
            return

    browser = find_browser()
    if browser is None:  # sin Edge ni Chrome: navegador por defecto, el servidor queda encendido
        webbrowser.open(URL)
        return

    subprocess.Popen([browser, f"--app={URL}", f"--user-data-dir={PROFILE}", "--no-first-run",
                      "--no-default-browser-check", "--window-size=1350,950"],
                     creationflags=NO_WINDOW)
    if started is None:
        return  # el servidor ya estaba encendido (otra ventana del panel lo maneja)

    time.sleep(5)
    while app_window_open():
        time.sleep(2)
    started.terminate()


if __name__ == "__main__":
    try:
        main()
    except Exception as e:  # pythonw no muestra errores: avisar con una ventana
        message(f"Error inesperado al abrir el panel:\n\n{e}", error=True)
