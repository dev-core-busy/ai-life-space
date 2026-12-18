"""Lautsprecher – Wiedergabe über den Controller (Warteschlange mit Prioritäten).

    lifespace.lautsprecher.abspielen(wav_bytes)                    # wartet bis zum Ende
    lifespace.lautsprecher.abspielen(wav_bytes, prioritaet=1, warten=False)
    lifespace.lautsprecher.sagen("Hallo!")                        # Sprachausgabe (TTS) des Controllers

Kleinere ``prioritaet`` wird zuerst gespielt (Standard 5). ``lautstaerke`` ist ein Faktor auf
die eingestellte Lautstärke; die Obergrenze legt der Controller fest.
"""

from __future__ import annotations

import base64

from .client import default_client


def abspielen(audio: bytes, prioritaet: int = 5, lautstaerke: float = 1.0, warten: bool = True,
              timeout: float | None = None) -> dict:
    return default_client().call("lautsprecher.abspielen", {
        "audio_base64": base64.b64encode(audio).decode(), "prioritaet": prioritaet,
        "lautstaerke": lautstaerke, "warten": warten}, timeout)


def sagen(text: str, prioritaet: int = 3, warten: bool = True, timeout: float | None = None,
          dialog: bool = True) -> dict:
    """Text sprechen (lokale Sprachausgabe des Controllers, Markdown und Links werden nicht vorgelesen).
    ``warten``: erst zurückkehren, wenn alles gesprochen ist. Während der Ausgabe hört das Mikrofon
    nicht hin (keine Rückkopplung). Das Gesagte erscheint auch als Text im Dialog der Oberfläche; ``dialog=False``
    nur, wenn das Skript denselben Text dort selbst zeigt (``dialog.antwort``)."""
    return default_client().call("lautsprecher.sagen", {"text": text, "prioritaet": prioritaet,
                                                        "warten": warten, "dialog": dialog}, timeout)
