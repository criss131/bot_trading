"""Arma el ZIP para pasarle el bot (o una actualización) a otra persona, SIN nada tuyo.

Uso:  python empaquetar.py         → dist/BotTrading_<versión>.zip
Lleva solo el código, el instalador, el actualizador y la guía. No lleva .env (claves), config.yaml,
velas, modelos, estado, logs, backups ni videos. Sirve igual para instalar de cero o para actualizar
(con actualizar.bat, que no toca los datos de quien lo recibe).
"""
from __future__ import annotations

import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
FILES = ["1 Instalar - doble clic aqui.bat", "2 Abrir el bot.bat", "3 Actualizar - arrastra aqui el ZIP nuevo.bat",
         "main.py", "panel.py", "abrir_panel.pyw", "actualizar.py", "requirements.txt", "config.default.yaml",
         ".env.example", "README.md", "LEEME PRIMERO.txt", "VERSION",
         "instalar.bat", "actualizar.bat", "empaquetar.bat", "empaquetar.py", "crear_accesos.ps1", "iniciar_panel.bat", "iniciar_bot.bat",
         "editar_claves.bat", "comparar_decision.bat"]
DIRS = ["bot", "assets", ".streamlit"]


def build(out_dir: Path | None = None) -> Path:
    ver = (ROOT / "VERSION").read_text(encoding="utf-8").split()[0]
    out = (out_dir or ROOT / "dist") / f"BotTrading_{ver}.zip"
    out.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for f in FILES:
            if (ROOT / f).exists():
                z.write(ROOT / f, f"BotTrading/{f}")
        for d in DIRS:
            for p in sorted((ROOT / d).rglob("*")):
                if p.is_file() and "__pycache__" not in p.parts and p.suffix != ".pyc":
                    z.write(p, f"BotTrading/{p.relative_to(ROOT).as_posix()}")
    names = zipfile.ZipFile(out).namelist()
    bad = [n for n in names if n.endswith((".env", "config.yaml", ".joblib")) or "/data/" in n or "/state/" in n]
    if bad:
        out.unlink()
        raise SystemExit(f"El paquete iba a llevar datos personales ({bad[:3]}): cancelado.")
    return out


if __name__ == "__main__":
    p = build(Path(sys.argv[1]) if len(sys.argv) > 1 else None)
    print(f"Listo: {p}  ({p.stat().st_size / 1e3:.0f} KB)")
    print("Pásale ese ZIP. Si ya tiene el bot instalado, que lo arrastre encima de actualizar.bat.")
