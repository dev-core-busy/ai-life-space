"""Lokale Spracherkennung mit faster-whisper (Hilfsprozess, siehe ``worker.py``).

    python -m controller.stt_worker <modellverzeichnis> <groesse> <repository> <revision>

Anfrage ``{"pcm_base64": … (s16le, mono, 16 kHz), "sprache": "de"}`` → ``{"text", "dauer_ms"}``.
Das Modell wird beim Start einmal geladen (feste Revision, siehe ``modelle.WHISPER``).
"""

from __future__ import annotations

import base64
import os
import re
import sys
import time

import numpy as np

os.environ.setdefault("HF_HUB_DISABLE_TELEMETRY", "1")
os.environ.setdefault("HF_HUB_DISABLE_PROGRESS_BARS", "1")

from .worker import dienen

# Bekannte Whisper-Halluzinationen bei Stille oder Rauschen (Untertitel-Abspänne aus den Trainingsdaten)
HALLUZINATION = re.compile(
    r"^\W*(untertitel(ung)? (im auftrag|von|der|des)|copyright|vielen dank (für'?s|fürs) (zuschauen|zusehen)"
    r"|bis zum nächsten mal|swr \d{4}|ard text|zdf|amara\.org|tschüss\W*$)", re.IGNORECASE)


class Erkennung:
    def __init__(self, verzeichnis: str, groesse: str, repo: str, revision: str):
        from faster_whisper import WhisperModel
        from huggingface_hub import snapshot_download

        pfad = os.path.join(verzeichnis, f"whisper-{groesse}")
        marke = os.path.join(pfad, ".lifespace-revision")
        try:
            vorhanden = open(marke).read().strip() == revision and os.path.isfile(os.path.join(pfad, "model.bin"))
        except OSError:
            vorhanden = False
        if not vorhanden:                # nur dann ins Netz – danach startet die Erkennung offline
            snapshot_download(repo, revision=revision, local_dir=pfad)
            with open(marke, "w") as fh:
                fh.write(revision)
        self.modell = WhisperModel(pfad, device="cpu", compute_type="int8",
                                   cpu_threads=max(1, min(8, (os.cpu_count() or 2) - 1)))

    def __call__(self, anfrage: dict) -> dict:
        start = time.monotonic()
        pcm = np.frombuffer(base64.b64decode(anfrage["pcm_base64"]), np.int16).astype(np.float32) / 32768.0
        teile, _ = self.modell.transcribe(pcm, language=anfrage.get("sprache") or "de", beam_size=1,
                                          vad_filter=True, condition_on_previous_text=False)
        text = " ".join(t.text.strip() for t in teile
                        if t.no_speech_prob < 0.6 and not HALLUZINATION.search(t.text.strip())).strip()
        return {"text": text, "dauer_ms": int((time.monotonic() - start) * 1000)}


if __name__ == "__main__":
    dienen(Erkennung(*sys.argv[1:5]))
