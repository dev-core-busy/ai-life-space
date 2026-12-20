"""Bildanalyse ohne LLM – Personen und Gesichter (OpenCV im Controller).

    r = lifespace.vision.analysieren()                 # aktuelles Kamerabild
    r = lifespace.vision.analysieren(jpg_bytes)        # eigenes Bild
    r["personen"]   → [{"box": [x, y, b, h], "konfidenz"}]
    r["gesichter"]  → [{"box", "konfidenz", "groesse", "schaerfe", "merkmale": [128 Werte], "bild_base64"}]

Gleiche Person, wenn ``aehnlichkeit(a, b) >= SCHWELLE`` (Kosinus-Ähnlichkeit der Gesichtsmerkmale).
"""

from __future__ import annotations

import base64

from .client import default_client

SCHWELLE = 0.363          # Empfehlung von OpenCV für SFace; höher = strenger


def analysieren(bild: bytes | None = None, personen: bool = True, gesichter: bool = True,
                mit_bild: bool = False, timeout: float | None = 120, nur_bei_aenderung: bool = False) -> dict:
    """``mit_bild``: das analysierte Kamerabild (JPEG, base64) mitliefern (``jpeg_base64``).

    ``nur_bei_aenderung`` (nur Kamerabild): Ist seit der letzten Analyse für dieses Skript nichts im Bild passiert,
    kommt ohne Rechenaufwand ``{"unveraendert": True, "ts"}`` zurück – dann gilt das vorige Ergebnis weiter.
    Personen zu suchen kostet etwa das Zehnfache der Gesichtssuche: ``personen=False``, wenn Gesichter reichen."""
    params = {"personen": personen, "gesichter": gesichter, "bild": mit_bild, "nur_bei_aenderung": nur_bei_aenderung}
    if bild is not None:
        params["jpeg_base64"] = base64.b64encode(bild).decode()
    return default_client().call("vision.analysieren", params, timeout)


def aehnlichkeit(a: list, b: list) -> float:
    """Kosinus-Ähnlichkeit zweier (L2-normierter) Merkmalsvektoren."""
    return float(sum(x * y for x, y in zip(a, b)))
