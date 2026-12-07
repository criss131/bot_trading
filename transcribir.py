"""Transcribe a texto los audios/videos de la carpeta videos/ (o los que pases como argumento).

Usa faster-whisper en tu PC (la primera vez descarga el modelo, ~500 MB).
Prefiere los .wav (16 kHz mono): se leen sin la librería de video, que en algunas versiones
no es compatible con faster-whisper. Guarda un .txt al lado de cada archivo.
"""
from __future__ import annotations

import sys
import wave
from pathlib import Path

import numpy as np
from faster_whisper import WhisperModel

ROOT = Path(__file__).resolve().parent
SR = 16000


def load_wav(path: Path) -> np.ndarray:
    with wave.open(str(path), "rb") as w:
        if w.getframerate() != SR or w.getnchannels() != 1 or w.getsampwidth() != 2:
            raise ValueError(f"{path.name}: el WAV debe ser 16 kHz, mono, 16 bits")
        raw = w.readframes(w.getnframes())
    return np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0


def load_any(path: Path):
    if path.suffix.lower() == ".wav":
        return load_wav(path)
    wav = path.with_suffix(".wav")
    if wav.exists():          # hay una versión WAV del mismo video: se usa esa
        return load_wav(wav)
    import av                  # último recurso: decodificar el video directamente
    chunks = []
    with av.open(str(path)) as c:
        res = av.AudioResampler(format="s16", layout="mono", rate=SR)
        for frame in c.decode(c.streams.audio[0]):
            for f in res.resample(frame):
                chunks.append(f.to_ndarray().reshape(-1))
        for f in res.resample(None):
            chunks.append(f.to_ndarray().reshape(-1))
    return np.concatenate(chunks).astype(np.float32) / 32768.0


def main() -> None:
    if sys.argv[1:]:
        files = [Path(a) for a in sys.argv[1:]]
    else:
        folder = ROOT / "videos"
        wavs = sorted(folder.glob("*.wav"))
        files = wavs + [m for m in sorted(folder.glob("*.mp4")) if not m.with_suffix(".wav").exists()]
    if not files:
        print("No hay archivos. Ponlos en la carpeta 'videos' o pásalos como argumento.")
        return
    print("Cargando el modelo de voz (la primera vez se descarga, puede tardar unos minutos)...")
    model = WhisperModel("small", device="cpu", compute_type="int8")
    for f in files:
        print(f"\nTranscribiendo {f.name} ...")
        audio = load_any(f)
        segments, _ = model.transcribe(audio, language="es", vad_filter=True, beam_size=5)
        lines = []
        for s in segments:
            m, sec = divmod(int(s.start), 60)
            line = f"[{m:02d}:{sec:02d}] {s.text.strip()}"
            print(line)
            lines.append(line)
        out = f.with_suffix(".txt")
        out.write_text("\n".join(lines) or "(no se detectó voz)", encoding="utf-8")
        print(f"→ Guardado en {out}")


if __name__ == "__main__":
    main()
