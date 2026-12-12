"""Mikrofon – geöffnet und verteilt vom Controller.

    wav = lifespace.mikrofon.aufnehmen(3)            # bytes (WAV, 16 kHz mono)
    text = lifespace.mikrofon.transkribieren(5)      # aufnehmen + STT

Dauerhaftes Zuhören (Konfiguration ``mikrofon.zuhoeren``) liefert Ereignisse:
``mikrofon.sprache``, ``mikrofon.transkript`` ({"text"}), ``mikrofon.weckwort``.
"""

from __future__ import annotations

import base64

from .client import default_client


def aufnehmen(sekunden: float = 3) -> bytes:
    r = default_client().call("mikrofon.aufnehmen", {"sekunden": sekunden}, sekunden + 30)
    return base64.b64decode(r["wav_base64"])


def transkribieren(sekunden: float = 5, sprache: str | None = None) -> str:
    return default_client().call("mikrofon.transkribieren", {"sekunden": sekunden, "sprache": sprache},
                                 sekunden + 120)["text"]
