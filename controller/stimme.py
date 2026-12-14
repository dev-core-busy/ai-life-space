"""Ist in einer Aufnahme überhaupt eine Stimme zu hören?

Die Lautstärke allein sagt das nicht: Tippen, ein Stuhl oder ein Lüfter sind auch laut. Whisper-artige Dienste
antworten auf solche Aufnahmen nicht mit „nichts“, sondern mit erfundenem Text aus ihren Trainingsdaten
(„Untertitelung des ZDF, 2020“, „Vielen Dank.“). Deshalb geht nur weiter, was das Sprachmodell Silero (liegt
faster-whisper bei, läuft lokal, einige Millisekunden je Aufnahme) als Stimme erkennt.
"""

from __future__ import annotations

import logging

log = logging.getLogger(__name__)

RATE = 16000
SCHWELLE = 0.5
MIN_SPRACHE_MS = 100
RAND_MS = 300                 # Luft vor und nach der Stimme, damit An- und Auslaute erhalten bleiben
_gemeldet = False


def nur_stimme(pcm: bytes) -> bytes:
    """Aufnahme (s16le, mono, 16 kHz) vom ersten bis zum letzten gesprochenen Laut; ``b""`` = keine Stimme."""
    global _gemeldet
    try:
        import numpy as np
        from faster_whisper.vad import VadOptions, get_speech_timestamps

        ton = np.frombuffer(pcm[:len(pcm) // 2 * 2], np.int16).astype(np.float32) / 32768.0
        teile = get_speech_timestamps(ton, VadOptions(threshold=SCHWELLE, min_speech_duration_ms=MIN_SPRACHE_MS,
                                                      min_silence_duration_ms=300, speech_pad_ms=0))
    except Exception as exc:  # noqa: BLE001 – lieber ungeprüft erkennen als gar nicht mehr zuhören
        if not _gemeldet:
            log.warning("Stimmprüfung nicht verfügbar: %s: %s", type(exc).__name__, exc)
            _gemeldet = True
        return pcm
    if not teile:
        return b""
    rand = RATE * RAND_MS // 1000
    return pcm[max(0, teile[0]["start"] - rand) * 2:(teile[-1]["end"] + rand) * 2]
