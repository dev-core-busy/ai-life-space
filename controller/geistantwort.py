"""Auf die Antwort des Geistes warten – so lange, wie er nachweislich daran arbeitet.

Das LLM einer Installation arbeitet Anfragen oft nacheinander ab. Steckt es in einer langen Antwort eines anderen
Skripts, braucht schon ein kurzer Aufruf des Geistes Minuten (live: 304 s für 476 Tokens – der Erzieher hatte nach
300 s aufgegeben, die Antwort kam 40 s später). Deshalb zwei Fristen: bis der Geist anfängt (er meldet
``dialog.denkt`` an den Fragenden) und – hat er angefangen – bis die Antwort fertig ist.
Genutzt von Erzieher, Schule/Oberstufe und dem Erinnerungstest des Prüfstands.
"""

from __future__ import annotations

import asyncio
from typing import Awaitable, Callable

BEGINN_S = 600          # bis der Geist sichtbar anfängt (er kann gerade selbst in einem langen LLM-Aufruf stecken)
FERTIG_S = 1200         # ab dem Anfang bis zur fertigen Antwort


def _kopf(text) -> str:
    return " ".join(str(text or "").split())[:200]


class GeistAntwort:
    """Je Fragendem (``an`` = Absender der Frage) höchstens eine offene Frage."""

    def __init__(self, an: str):
        self.an = an
        self._antwort: asyncio.Future | None = None
        self._begonnen: asyncio.Event | None = None
        self._frage = ""

    def ereignis(self, event: dict):
        """Vom Controller für ``dialog.denkt`` und ``dialog.antwort`` aufgerufen. Gehört die Meldung erkennbar zu
        einer anderen (älteren) Frage, zählt sie nicht – sonst hielte eine späte Antwort die neue Frage für erledigt."""
        d = event.get("data") if isinstance(event.get("data"), dict) else {}
        if not self._antwort or self._antwort.done() or d.get("an") != self.an:
            return
        if event.get("topic") == "dialog.denkt":
            if self._begonnen and (not d.get("text") or _kopf(d.get("text")) == self._frage):
                self._begonnen.set()
        elif event.get("topic") == "dialog.antwort":
            if not d.get("auf") or _kopf(d.get("auf")) == self._frage:
                # „Ich kann gerade nicht denken“ ist keine Antwort: Als solche gezählt, hieß jeder Token-Mangel „falsch erinnert“
                self._antwort.set_result(None if d.get("stoerung") else str(d.get("text") or ""))

    async def fragen(self, publish: Callable[[str, dict], Awaitable], daten: dict,
                     beginn_s: float = BEGINN_S, fertig_s: float = FERTIG_S) -> str | None:
        """Sendet ``daten`` als ``dialog.eingabe`` und liefert die Antwort – oder None, wenn der Geist nicht
        binnen ``beginn_s`` anfängt, nach dem Anfang nicht binnen ``fertig_s`` fertig wird oder ihm das LLM fehlte."""
        loop = asyncio.get_running_loop()
        self._antwort, self._begonnen = loop.create_future(), asyncio.Event()
        self._frage = _kopf(daten.get("text"))
        antwort, begonnen = self._antwort, self._begonnen
        warte_beginn = asyncio.ensure_future(begonnen.wait())
        try:
            await publish("dialog.eingabe", daten)
            await asyncio.wait({antwort, warte_beginn}, timeout=beginn_s, return_when=asyncio.FIRST_COMPLETED)
            if antwort.done():
                return antwort.result()
            if not begonnen.is_set():
                return None
            return await asyncio.wait_for(asyncio.shield(antwort), fertig_s)
        except asyncio.TimeoutError:
            return None
        finally:
            warte_beginn.cancel()
            if not antwort.done():
                antwort.cancel()
            self._antwort = self._begonnen = None
