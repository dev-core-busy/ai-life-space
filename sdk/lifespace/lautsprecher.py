"""Lautsprecher – Wiedergabe über den Controller (Warteschlange mit Prioritäten).

    lifespace.lautsprecher.abspielen(wav_bytes)                    # wartet bis zum Ende
    lifespace.lautsprecher.abspielen(wav_bytes, prioritaet=1, warten=False)
    lifespace.lautsprecher.sagen("Hallo!")                        # Sprachausgabe (TTS) des Controllers

Zu hören ist nur der Geist im Gespräch mit dem Menschen. Andere Skripte, Fähigkeiten und Probeläufe sind stumm und
bekommen ``{"stumm": True, "grund": …}`` zurück.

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
          dialog: bool = True, sitzung: str = "") -> dict:
    """Text sprechen (lokale Sprachausgabe des Controllers, Markdown und Links werden nicht vorgelesen).
    ``warten``: erst zurückkehren, wenn alles gesprochen ist. Während der Ausgabe hört das Mikrofon
    nicht auf mich (keine Rückkopplung) – fällt mir aber jemand ins Wort, verstumme ich und im Ergebnis steht
    ``unterbrochen``. ``sitzung``: Kennung einer Antwort, die Satz für Satz in mehreren Aufrufen kommt
    (``warten=False``; danach ``ausgesprochen(sitzung)``). Das Gesagte steht NICHT im Dialog (der ist das Gespräch zwischen
    Mensch und Geist); der Controller meldet es als Ereignis ``lautsprecher.ansage``. ``dialog=False``: Teil einer Antwort,
    die im Dialog steht (``dialog.antwort``) – dann ohne dieses Ereignis."""
    return default_client().call("lautsprecher.sagen", {"text": text, "prioritaet": prioritaet,
                                                        "warten": warten, "dialog": dialog,
                                                        **({"sitzung": sitzung} if sitzung else {})}, timeout)


def ausgesprochen(sitzung: str = "", timeout: float | None = None) -> dict:
    """Wartet, bis alles gesprochen ist: ``{"unterbrochen": bool, "gehoert_s": Sekunden, die zu hören waren}``."""
    return default_client().call("lautsprecher.ausgesprochen", {"sitzung": sitzung}, timeout)
