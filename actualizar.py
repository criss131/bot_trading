"""Actualiza el bot con un ZIP nuevo SIN tocar lo que es del usuario.

Uso:  actualizar.bat            (busca el BotTrading*.zip más reciente en esta carpeta o en Descargas)
      actualizar.bat ruta\\al\\BotTrading.zip   (o arrastra el ZIP encima de actualizar.bat)
      python actualizar.py --github   (descarga la última versión del repositorio de GitHub; lo usa el panel)

Nunca se tocan: claves (.env), tu configuración (config.yaml), velas (data), modelos entrenados (models),
estado de los bots (state), logs, archivo, backups ni el entorno de Python (.venv).
Antes de copiar nada guarda una copia del código actual en backups/codigo_<fecha>.zip.
"""
from __future__ import annotations

import io
import json
import shutil
import subprocess
import sys
import zipfile
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent
KEEP = {".env", "config.yaml"}                                   # archivos del usuario
KEEP_DIRS = {"data", "models", "state", "logs", "archivo", "backups", ".venv", ".panel_browser", "updates"}


def find_zip(arg: str | None) -> Path | None:
    if arg:
        p = Path(arg).expanduser()
        return p if p.exists() else None
    cands = []
    for d in (ROOT, ROOT / "updates", Path.home() / "Downloads", Path.home() / "Descargas"):
        if d.exists():
            cands += [p for p in d.glob("BotTrading*.zip") if p.is_file()]
    return max(cands, key=lambda p: p.stat().st_mtime) if cands else None


def running_bots() -> list[str]:
    try:
        import psutil
    except ImportError:
        return []
    out = []
    for lf in (ROOT / "state").glob("*.launch.json") if (ROOT / "state").exists() else []:
        try:
            pid = json.loads(lf.read_text(encoding="utf-8")).get("pid")
            if pid and psutil.pid_exists(pid) and "main.py" in " ".join(psutil.Process(pid).cmdline()):
                out.append(lf.name.removesuffix(".launch.json"))
        except Exception:  # noqa: BLE001
            continue
    return out


def protected(rel: Path) -> bool:
    return rel.parts[0] in KEEP_DIRS or (len(rel.parts) == 1 and rel.name in KEEP)


def members(z: zipfile.ZipFile) -> list[tuple[zipfile.ZipInfo, Path]]:
    """Archivos del ZIP con la ruta relativa a la carpeta del bot (acepta ZIPs con o sin carpeta raíz)."""
    names = [i for i in z.infolist() if not i.is_dir()]
    tops = {Path(i.filename).parts[0] for i in names}
    strip = len(tops) == 1 and not any(Path(i.filename).name == "main.py" and len(Path(i.filename).parts) == 1
                                       for i in names)
    out = []
    for i in names:
        rel = Path(*Path(i.filename).parts[1:]) if strip else Path(i.filename)
        if not rel.parts or rel.is_absolute() or ".." in rel.parts:
            continue
        out.append((i, rel))
    return out


def backup_code() -> Path:
    dest = ROOT / "backups" / f"codigo_{datetime.now():%Y%m%d_%H%M%S}.zip"
    dest.parent.mkdir(exist_ok=True)
    with zipfile.ZipFile(dest, "w", zipfile.ZIP_DEFLATED) as z:
        for p in ROOT.rglob("*"):
            rel = p.relative_to(ROOT)
            if p.is_file() and not protected(rel) and "__pycache__" not in rel.parts:
                z.write(p, rel.as_posix())
    return dest


def merge_config() -> list[str]:
    """Agrega a tu config.yaml las opciones nuevas de config.default.yaml (sin cambiar tus valores)."""
    from ruamel.yaml import YAML
    user_p, def_p = ROOT / "config.yaml", ROOT / "config.default.yaml"
    if not def_p.exists():
        return []
    if not user_p.exists():
        shutil.copy(def_p, user_p)
        return ["config.yaml creado con los valores recomendados"]
    y = YAML()
    y.preserve_quotes = True
    user, new = y.load(user_p.read_text(encoding="utf-8")), y.load(def_p.read_text(encoding="utf-8"))
    added = []

    def walk(u, d, path=""):
        for k, v in d.items():
            if k not in u:
                u[k] = v
                added.append(f"{path}{k}")
            elif hasattr(v, "items") and hasattr(u[k], "items"):
                walk(u[k], v, f"{path}{k}.")

    walk(user, new)
    if added:
        shutil.copy(user_p, ROOT / "backups" / f"config_{datetime.now():%Y%m%d_%H%M%S}.yaml")
        buf = io.StringIO()
        y.dump(user, buf)
        user_p.write_text(buf.getvalue(), encoding="utf-8")
    return [f"opción nueva en config.yaml: {a}" for a in added]


def version(text: str | None) -> str:
    return (text or "").strip().splitlines()[0] if text else "?"


def local_version() -> str:
    p = ROOT / "VERSION"
    return version(p.read_text(encoding="utf-8")) if p.exists() else "?"


def vtuple(v: str) -> tuple:
    out = []
    for part in v.strip().lstrip("vV").split("."):
        digits = "".join(c for c in part if c.isdigit())
        out.append(int(digits) if digits else 0)
    return tuple(out)


# ---------------------------------------------------------------- actualizar desde GitHub
DEFAULT_REPO, DEFAULT_BRANCH = "criss131/bot_trading", "main"
API = "https://api.github.com"


class UpdateError(Exception):
    """Algo impidió consultar o descargar la actualización (mensaje listo para mostrar)."""


def repo_cfg() -> tuple[str, str]:
    """Repositorio y rama de donde salen las actualizaciones (sección updates de config.yaml)."""
    for name in ("config.yaml", "config.default.yaml"):
        p = ROOT / name
        if not p.exists():
            continue
        try:
            import yaml
            u = (yaml.safe_load(p.read_text(encoding="utf-8")) or {}).get("updates") or {}
            if u.get("repo"):
                return str(u["repo"]).strip(), str(u.get("branch") or DEFAULT_BRANCH).strip()
        except Exception:  # noqa: BLE001
            continue
    return DEFAULT_REPO, DEFAULT_BRANCH


def _token() -> str | None:
    """Clave de solo lectura para repositorios privados (UPDATE_TOKEN en .env). Nunca se muestra."""
    try:
        from dotenv import dotenv_values
        return (dotenv_values(ROOT / ".env").get("UPDATE_TOKEN") or "").strip() or None
    except Exception:  # noqa: BLE001
        return None


def _get(path: str, accept: str = "application/vnd.github+json", timeout: float = 15):
    import requests
    tok = _token()
    h = {"Accept": accept, "User-Agent": "BotTrading-actualizador", "X-GitHub-Api-Version": "2022-11-28"}
    if tok:
        h["Authorization"] = f"Bearer {tok}"
    try:
        r = requests.get(f"{API}{path}", headers=h, timeout=timeout)
    except requests.RequestException as e:
        raise UpdateError(f"No hay conexión con GitHub ({type(e).__name__}). Revisa el internet.") from e
    if r.status_code == 404:
        repo = repo_cfg()[0]
        raise UpdateError(f"No encuentro el repositorio {repo}. " + (
            "Si es privado, pon la clave de actualización en el panel (pestaña Conexión)." if not tok else
            "La clave de actualización no tiene acceso a ese repositorio."))
    if r.status_code == 401:
        raise UpdateError("La clave de actualización no es válida o se venció: crea otra y guárdala en el panel.")
    if r.status_code == 403:
        raise UpdateError("GitHub limitó las consultas por un rato. Prueba de nuevo en una hora.")
    if r.status_code >= 400:
        raise UpdateError(f"GitHub respondió {r.status_code}.")
    return r


def check_github(timeout: float = 15) -> dict:
    """¿Hay una versión nueva en GitHub? No descarga ni cambia nada."""
    repo, branch = repo_cfg()
    remote = version(_get(f"/repos/{repo}/contents/VERSION?ref={branch}", "application/vnd.github.raw",
                          timeout).text)
    info = {"repo": repo, "branch": branch, "local": local_version(), "remote": remote,
            "git": (ROOT / ".git").exists(), "message": "", "date": ""}
    try:
        c = _get(f"/repos/{repo}/commits/{branch}", timeout=timeout).json()["commit"]
        info["message"], info["date"] = c["message"].strip(), c["committer"]["date"]
    except (UpdateError, KeyError, ValueError):
        pass
    info["newer"] = vtuple(remote) > vtuple(info["local"])
    return info


def download_github() -> Path:
    repo, branch = repo_cfg()
    info = check_github()
    r = _get(f"/repos/{repo}/zipball/{branch}", timeout=120)
    dest = ROOT / "updates" / f"BotTrading_github_{info['remote']}.zip"
    dest.parent.mkdir(exist_ok=True)
    dest.write_bytes(r.content)
    return dest


def update_github() -> int:
    print("\n  ===== Actualizar el bot desde GitHub =====\n")
    busy = running_bots()
    if busy:
        print("  Hay bots corriendo: " + ", ".join(busy) + ". Detenlos desde el panel y vuelve a intentarlo. "
              "No se cambió nada.")
        return 1
    if (ROOT / ".git").exists():  # carpeta de desarrollo: se actualiza con git, sin pisar cambios locales
        print("  Esta carpeta es un repositorio git: actualizo con 'git pull'.")
        r = subprocess.run(["git", "pull", "--ff-only"], cwd=str(ROOT), capture_output=True, text=True,
                           encoding="utf-8", errors="replace")
        print("  " + (r.stdout + r.stderr).strip().replace("\n", "\n  "))
        if r.returncode:
            print("  [!] git pull no pudo actualizar (¿cambios sin subir?). No se cambió nada.")
            return 1
        _after_update()
        return 0
    try:
        zp = download_github()
    except UpdateError as e:
        print(f"  {e}")
        return 1
    print(f"  Descargado: {zp.relative_to(ROOT)}")
    return apply_zip(zp)


def _after_update() -> None:
    for line in merge_config():
        print("  " + line)
    req = ROOT / "requirements.txt"
    py = ROOT / ".venv" / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")
    if req.exists() and py.exists():
        print("  Revisando dependencias (puede tardar un poco)...")
        r = subprocess.run([str(py), "-m", "pip", "install", "-r", str(req), "--quiet"], cwd=str(ROOT))
        if r.returncode:
            print("  [!] No se pudieron instalar las dependencias: ejecuta instalar.bat.")


def main(argv: list[str]) -> int:
    if len(argv) > 1 and argv[1] == "--github":
        return update_github()
    print("\n  ===== Actualizar el bot =====\n")
    zp = find_zip(argv[1] if len(argv) > 1 else None)
    if zp is None:
        print("  No encontré el ZIP de la actualización. Ponlo en esta carpeta (o en Descargas) con un nombre que\n"
              "  empiece por BotTrading, o arrástralo encima de actualizar.bat.")
        return 1
    return apply_zip(zp)


def apply_zip(zp: Path) -> int:
    busy = running_bots()
    if busy:
        print("  Hay bots corriendo: " + ", ".join(busy) + "\n  Detenlos desde el panel (pestaña Bots) y vuelve a "
              "intentarlo. No se cambió nada.")
        return 1
    with zipfile.ZipFile(zp) as z:
        files = members(z)
        if not any(rel.as_posix() == "main.py" for _, rel in files):
            print(f"  {zp.name} no parece una actualización del bot (no trae main.py). No se cambió nada.")
            return 1
        old_v = version((ROOT / "VERSION").read_text(encoding="utf-8") if (ROOT / "VERSION").exists() else None)
        new_v = next((version(z.read(i).decode("utf-8")) for i, rel in files if rel.as_posix() == "VERSION"), "?")
        print(f"  Versión actual: {old_v}  →  nueva: {new_v}\n  Archivo: {zp}")
        bk = backup_code()
        print(f"  Copia del código actual: {bk.relative_to(ROOT)}")
        n = skipped = 0
        for info, rel in files:
            if protected(rel):
                skipped += 1
                continue
            dest = ROOT / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(z.read(info))
            n += 1
    print(f"  Código actualizado: {n} archivos ({skipped} del ZIP se ignoraron por ser datos del usuario).")
    _after_update()
    print("\n  Listo. Se conservaron tus claves, tu configuración, las velas y los modelos entrenados.\n"
          "  Abre el panel de nuevo y vuelve a iniciar tus bots.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
