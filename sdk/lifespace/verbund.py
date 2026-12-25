"""Verbund – Gespräch und Wissensaustausch mit anderen Geistern (andere ai-life-space-Installationen).

    lifespace.verbund.status()                        # {"aktiv", "name", "partner": [{"name", "erlaubt", "erreichbar"}]}
    lifespace.verbund.senden("ARIS", "Was hast du heute gelernt?")
    lifespace.verbund.senden("ARIS", "Danke!", antwort_auf=nachricht_id, ende=True)
    lifespace.verbund.wissen("ARIS", "einsichten", suche="Sprache")   # {"liste": [{"text", "stimmen"}]}
    lifespace.verbund.wissen("ARIS", "faehigkeit", name="tage_zwischen")  # {"name", "beschreibung", "code"}

Eingehende Nachrichten kommen als Ereignis ``verbund.nachricht`` vom Controller (``von == "controller"``):
``{"id", "von", "text", "faden", "runde", "antwort_auf", "ende", "runden_max"}``. Wer antwortet, gibt
``antwort_auf=id`` an – Faden und Runde setzt der Controller. Ein Faden endet nach ``runden_max`` Nachrichten
oder mit ``ende=True``; je Partner gelten Stundengrenzen. Abgeschaltet (Kopfzeile) oder gesperrt → ``LifespaceError``.
Ist der Partner nur gerade nicht da, hebt der Controller die Nachricht auf (``wartet``) und liefert sie nach.
"""

from __future__ import annotations

from .client import default_client


def status() -> dict:
    return default_client().call("verbund.status")


def senden(an: str, text: str, antwort_auf: str | None = None, ende: bool = False) -> dict:
    """Liefert ``{"id", "faden", "runde", "ende", "an", "wartet", "grund"}``."""
    return default_client().call("verbund.senden", {"an": an, "text": text, "antwort_auf": antwort_auf, "ende": ende},
                                 60)


def unbeantwortet() -> list[dict]:
    """Nachrichten anderer Geister aus den letzten 24 h, auf die noch keine Antwort hinausging (Felder wie im Ereignis)."""
    return default_client().call("verbund.unbeantwortet")["liste"]


def wissen(von: str, art: str = "einsichten", suche: str = "", name: str = "", faden: str | None = None) -> dict:
    """art: ``einsichten`` | ``erinnerungen`` | ``personen`` | ``vorgaben`` | ``faehigkeiten`` | ``faehigkeit`` (mit ``name``:
    Quelltext). Beantwortet aus der laufend abgeglichenen Kopie, auch wenn der Partner gerade aus ist. ``faden``: Gespräch, zu dem
    die Abfrage gehört (erscheint dann im Verlauf in diesem Gespräch)."""
    return default_client().call("verbund.wissen", {"von": von, "art": art, "suche": suche, "name": name,
                                                    **({"faden": faden} if faden else {})}, 60)


def gemeinsam(art: str) -> list[dict]:
    """``personen``, ``vorgaben``, ``einsichten`` oder ``gesichter`` (mit Merkmalen) aller Partner, jeder Eintrag mit ``von`` (Name des Geistes)."""
    return default_client().call("verbund.gemeinsam", {"art": art})["liste"]
