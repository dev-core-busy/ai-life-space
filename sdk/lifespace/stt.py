"""Spracherkennung über das im Controller konfigurierte STT."""

from __future__ import annotations

import base64

from .client import default_client


def transkribieren(audio: bytes, sprache: str | None = None, timeout: float | None = 180) -> str:
    """Audio (WAV, MP3, OGG …) → Text."""
    return default_client().call("stt.transkribieren", {"audio_base64": base64.b64encode(audio).decode(),
                                                        "sprache": sprache}, timeout)["text"]
