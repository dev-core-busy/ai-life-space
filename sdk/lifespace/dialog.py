"""Entstehende Antwort im Chat zeigen, während sie noch formuliert wird.

    lifespace.dialog.teil("Das Wetter wird")                      # bisheriger Text (immer vollständig, nicht nur das Neue)
    lifespace.dialog.teil(taetigkeit="sucht im Internet")         # was gerade geschieht
    lifespace.events.publish("dialog.antwort", {"text": "…"})     # die fertige Antwort ersetzt den Zwischenstand
"""

from __future__ import annotations

from .client import default_client


def teil(text: str = "", taetigkeit: str = ""):
    """Zwischenstand melden, ohne auf den Controller zu warten. Beides leer = Anzeige löschen."""
    default_client().start("dialog.teil", {"text": text, "taetigkeit": taetigkeit})
