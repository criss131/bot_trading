"""Publica una actualización en GitHub (solo para quien mantiene el bot).

Sube la versión nueva al repositorio; los paneles de los demás la ven en Conexión → Actualizaciones
(y como aviso arriba, en la cabecera) y se actualizan con un botón, sin perder sus datos.

Uso: publicar_actualizacion.bat  (o python publicar.py)
"""
from __future__ import annotations

import subprocess
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent
PERSONAL_FILES = [".env", "config.yaml"]
PERSONAL_DIRS = ["data", "models", "state", "logs", "backups", "videos", "archivo", ".venv", "updates", "dist"]


def git(*args: str, check: bool = True) -> subprocess.CompletedProcess:
    r = subprocess.run(["git", *args], cwd=str(ROOT), capture_output=True, text=True, encoding="utf-8",
                       errors="replace")
    if check and r.returncode:
        raise SystemExit(f"  git {' '.join(args)} falló:\n  {(r.stdout + r.stderr).strip()}")
    return r


def personal_tracked() -> list[str]:
    tracked = git("ls-files").stdout.splitlines()
    return [f for f in tracked if f in PERSONAL_FILES or f.split("/")[0] in PERSONAL_DIRS]


def bump(v: str) -> str:
    parts = (v.split(".") + ["0", "0", "0"])[:3]
    try:
        parts[2] = str(int(parts[2]) + 1)
    except ValueError:
        return v
    return ".".join(parts)


def main() -> int:
    print("\n  ===== Publicar actualización en GitHub =====\n")
    if git("--version", check=False).returncode:
        print("  Falta Git: instálalo desde https://git-scm.com/download/win")
        return 1
    if not (ROOT / ".git").exists():
        print("  Esta carpeta no es un repositorio git. Primero súbela con subir_a_github.bat.")
        return 1
    bad = personal_tracked()
    if bad:
        print("  CANCELADO: estos archivos personales están en el repositorio:\n    " + "\n    ".join(bad[:20]) +
              "\n  Quítalos con: git rm -r --cached <archivo>  (no se borran de tu PC)")
        return 1
    vp = ROOT / "VERSION"
    cur = vp.read_text(encoding="utf-8").split()[0] if vp.exists() else "1.0.0"
    print(f"  Versión actual: {cur}")
    new = input(f"  Versión nueva [{bump(cur)}]: ").strip() or bump(cur)
    desc = input("  ¿Qué cambia? (una línea, la verán los demás en el panel): ").strip() or "Mejoras"
    vp.write_text(f"{new}\n{date.today():%Y-%m-%d}\n", encoding="utf-8")
    git("add", "-A")
    bad = personal_tracked()
    if bad:
        git("reset", "-q")
        print("  CANCELADO: se iban a subir archivos personales: " + ", ".join(bad[:10]))
        return 1
    print("\n  Cambios que se publican:")
    print("  " + (git("status", "--short").stdout.strip().replace("\n", "\n  ") or "(solo la versión)"))
    if input("\n  Escribe SI para publicar: ").strip().upper() != "SI":
        git("reset", "-q")
        print("  No se publicó nada (VERSION quedó en " + new + "; puedes volver a intentarlo).")
        return 0
    git("commit", "-q", "-m", f"v{new}: {desc}")
    print("  Subiendo a GitHub... (si se abre el navegador, entra con tu cuenta)")
    r = subprocess.run(["git", "push", "-u", "origin", "HEAD"], cwd=str(ROOT))
    if r.returncode:
        print("  [!] No se pudo subir. El cambio quedó guardado en tu PC: vuelve a ejecutar este archivo "
              "o 'git push' cuando se arregle.")
        return 1
    print(f"\n  Listo: versión {new} publicada. Los paneles la verán en Conexión → Actualizaciones.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
