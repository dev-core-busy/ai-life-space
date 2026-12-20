"""Ins Wort fallen: Während das System spricht, hört das Mikrofon mit – redet ein Mensch dazwischen, verstummt es.

Lautstärke allein genügt nicht: Im Mikrofon steckt auch die eigene Stimme aus dem Lautsprecher. Deshalb entscheidet das
Gesagte. Als Einwurf zählt ein Stoppwort („stopp“, „warte“, „Moment“ …), das Weckwort oder mehrere Wörter, die das System
gerade NICHT selbst gesprochen hat. Alles andere – Echo, ein gemurmeltes „mhm“, Geräusche – lässt es weiterreden.
"""

from __future__ import annotations

import asyncio
import difflib
import logging
import re
from typing import Awaitable, Callable

log = logging.getLogger(__name__)

STUECK_MS = 100              # Länge eines Mikrofonstücks (hardware.CHUNK_MS)
PRUEFEN_AB_MS = 500          # so viel neu Gesprochenes, bevor (erneut) erkannt wird
KURZ_AB_MS = 200             # … bzw. ein kurzer Ruf („Stopp!“), sobald danach KURZ_STILLE_MS Ruhe ist
KURZ_STILLE_MS = 300
VERGESSEN_MS = 1000          # danach gehört Gesagtes nicht mehr zusammen
HOECHSTENS_MS = 10_000
ECHOS_MAX = 3                # so oft in Folge nur die eigene Stimme: in dieser Ansage nicht weiter prüfen (kostet Erkennung)
FREMD_AB_MS = 1200           # vorher ist eine Stimme nicht sicher genug als fremd zu erkennen
FREMDE_WOERTER = 3           # so viele Wörter, die nicht von mir stammen, sind ein Einwurf
FREMD_ANTEIL = 0.5

_STOPP = r"(?:stopp?|halt|warte|moment|ruhe|still|aufhören|hör auf|genug|schluss|pause|nein)"
STOPPWORT = re.compile(rf"\b{_STOPP}\b", re.IGNORECASE)
NUR_STOPP = re.compile(rf"^(?:\W*\b(?:{_STOPP}|sei|bitte|danke|mal|kurz|jetzt|eben|ok|okay|gut|ja|es|das|ist|reicht)\b)+\W*$",
                       re.IGNORECASE)


def _woerter(text: str) -> list[str]:
    return re.findall(r"[a-zäöüß0-9]+", (text or "").lower())


def fremde_woerter(gehoert: str, gesagt: list[str]) -> list[str]:
    """Gehörte Wörter, die ich nicht selbst gesprochen habe (ähnlich Verstandenes zählt als eigenes)."""
    eigene = {w for t in gesagt for w in _woerter(t)}
    return [w for w in _woerter(gehoert)
            if w not in eigene and not (len(w) > 3 and difflib.get_close_matches(w, eigene, 1, 0.8))]


def bewerten(gehoert: str, gesagt: list[str], weckwort_dabei: Callable[[str], bool] = lambda t: False) -> str:
    """``ja`` = ein Mensch redet dazwischen, ``echo`` = meine eigene Stimme, ``nein`` = (noch) nicht zu sagen."""
    woerter = _woerter(gehoert)
    if not woerter:
        return "nein"
    fremd = fremde_woerter(gehoert, gesagt)
    if STOPPWORT.search(" ".join(fremd)) or (weckwort_dabei(gehoert) and not any(weckwort_dabei(t) for t in gesagt)):
        return "ja"
    if len(fremd) >= FREMDE_WOERTER and len(fremd) / len(woerter) >= FREMD_ANTEIL:
        return "ja"
    if any(woerter[i:i + FREMDE_WOERTER] == fremd[j:j + FREMDE_WOERTER]
           for i in range(len(woerter) - FREMDE_WOERTER + 1) for j in range(len(fremd) - FREMDE_WOERTER + 1)):
        return "ja"                              # erst mein Echo, dann am Stück etwas anderes: da redet jemand hinein
    return "echo" if len(fremd) / len(woerter) < FREMD_ANTEIL else "nein"


def nur_stopp(text: str) -> bool:
    """Nur „stopp“, „warte mal“ …: verstummen genügt, darauf braucht niemand eine Antwort."""
    return bool(STOPPWORT.search(text or "") and NUR_STOPP.match(text or ""))


class Mithoeren:
    """Sammelt, was während der eigenen Ansage zu hören ist, und lässt es prüfen. ``angenommen`` = ein Mensch redet;
    das bis dahin Gesammelte ist der Anfang seiner Äußerung (``abholen``) – so geht kein Wort verloren."""

    def __init__(self, pruefen: Callable[[bytes], Awaitable[str]] | None = None):
        self.pruefen = pruefen
        self.echos = 0
        self._lauf = 0
        self._auftrag: asyncio.Task | None = None
        self.leeren()

    def leeren(self):
        self._lauf += 1                          # ein noch laufendes Prüfergebnis gilt nicht mehr
        self._auftrag = None
        self.puffer = bytearray()
        self.laut_ms = self.still_ms = self._geprueft_ms = 0
        self._kurz_geprueft = False
        self.angenommen = False

    @property
    def wartet(self) -> bool:
        return bool(self._auftrag and not self._auftrag.done())

    def abholen(self) -> tuple[bytearray, int, int]:
        """(Ton, Stille am Ende in ms, Gesprochenes in ms)"""
        out = self.puffer, self.still_ms, self.laut_ms
        self.leeren()
        return out

    def stueck(self, chunk: bytes, laut: bool):
        if not laut and not self.laut_ms:
            self.puffer = bytearray(chunk)       # ein Stück Vorlauf: der Anlaut ist oft leise
            return
        self.puffer += chunk
        if laut:
            self.laut_ms += STUECK_MS
            self.still_ms, self._kurz_geprueft = 0, False
        else:
            self.still_ms += STUECK_MS
        if self.wartet or self.angenommen:
            return
        neu = self.laut_ms - self._geprueft_ms
        kurz = not self._kurz_geprueft and self.still_ms >= KURZ_STILLE_MS and neu >= KURZ_AB_MS
        if self.pruefen and self.echos < ECHOS_MAX and (neu >= PRUEFEN_AB_MS or kurz):
            self._geprueft_ms, self._kurz_geprueft = self.laut_ms, kurz
            self._auftrag = asyncio.create_task(self._pruefe(bytes(self.puffer), self._lauf))
        elif self.still_ms >= VERGESSEN_MS or len(self.puffer) > HOECHSTENS_MS * 32:
            self.leeren()

    async def _pruefe(self, pcm: bytes, lauf: int):
        try:
            urteil = await self.pruefen(pcm)
        except Exception as exc:  # noqa: BLE001 – im Zweifel weiterreden
            log.warning("Einwurf prüfen: %s: %s", type(exc).__name__, exc)
            urteil = "nein"
        if lauf != self._lauf:
            return
        if urteil == "ja":
            self.angenommen = True
        elif urteil == "fremd":                  # eine andere Stimme: vergessen und frisch weiterhören
            self.leeren()
        elif urteil == "echo":
            self.leeren()
            self.echos += 1
        else:
            self.echos = 0
