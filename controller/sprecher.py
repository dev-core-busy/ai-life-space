"""Nur auf die eigene Stimme hören.

Das Mikrofon hört auch Fernseher, Videos und Gespräche anderer. Ob überhaupt jemand spricht (``stimme.py``), genügt
deshalb nicht: Bevor aus Ton Text wird, vergleicht sherpa-onnx ihn mit der einmal eingesprochenen Stimme. Was nicht
passt, wird verworfen, ohne dass die Spracherkennung es je bekommt; aus gemischten Aufnahmen bleiben nur die eigenen
Stellen. Das Stimmprofil ist ein Zahlenvektor in ``data/stimmprofil.json`` (nur für den Dienst lesbar); die Aufnahme
selbst wird nicht gespeichert. Das Profil geht an die verbundenen Installationen (``abgleich.py``) und sonst nirgendwohin:
Wer bei einem Geist eingesprochen hat, wird auch vom anderen erkannt. Ein hier eingesprochenes Profil geht immer vor.
"""

from __future__ import annotations

import asyncio
import base64
import importlib.util
import json
import logging
import os
import time
from dataclasses import dataclass
from pathlib import Path

from .modelle import KATALOG, Modelle
from .stimme import nur_stimme
from .worker import Worker

log = logging.getLogger(__name__)

RATE = 16000
MODELL = "sprecher"
KURZ_S = 1.0                  # darunter ist der Vergleich unsicherer …
KURZ_NACHLASS = 0.08          # … und es genügt etwas weniger Ähnlichkeit („Ja.“)
SCHNIPSEL_S = 0.8             # weniger Eigenes in einer längeren Aufnahme ist Zufall
LUECKE = int(0.8 * RATE)      # kürzere fremde Stellen zwischen zwei eigenen bleiben drin (Pause, Husten)
ANLERNEN_MIN_S = 8.0          # so viel wirkliche Sprache braucht ein Profil
EINHEITLICH_MIN = 0.45        # weichen Teile der Aufnahme stärker ab, sprach noch jemand


class SprecherFehler(Exception):
    pass


@dataclass(frozen=True)
class Urteil:
    ich: bool
    wert: float               # Ähnlichkeit der ähnlichsten Stelle (1 = gleich)
    pcm: bytes                # nur die eigenen Stellen
    dauer_s: float            # Sprache in der Aufnahme
    entfernt_s: float = 0.0


def eigene_stellen(teile: list, laenge: int, grenze: float) -> list[tuple[int, int]]:
    """Abschnitte, in denen die eigene Stimme überwiegt: Jeder Punkt zählt mit dem Mittel der Fenster, die ihn abdecken."""
    raster = RATE // 10
    n = max(1, -(-laenge // raster))
    summe, zahl = [0.0] * n, [0] * n
    for a, e, wert in teile:
        for i in range(a // raster, min(n, -(-e // raster))):
            summe[i] += wert
            zahl[i] += 1
    stellen: list[list[int]] = []
    for i in range(n):
        if zahl[i] and summe[i] / zahl[i] >= grenze:
            a, e = i * raster, min(laenge, (i + 1) * raster)
            if stellen and a - stellen[-1][1] <= LUECKE:
                stellen[-1][1] = e
            else:
                stellen.append([a, e])
    return [(a, e) for a, e in stellen]


class Sprecher:
    def __init__(self, modelle: Modelle, datei: Path):
        self.modelle, self.datei = modelle, datei
        self.worker = Worker("controller.sprecher_worker", [str(modelle.pfad(KATALOG[MODELL][0].pfad))], leerlauf_s=900,
                             timeout_s=30, name="Stimmvergleich")
        self.fehler = ""
        self.fremd_zeit = 0.0                  # monotonic: zuletzt eine andere Stimme überhört
        self.profil: dict | None = None        # mit ``von``: vom Partner übernommen (steht nur in dessen Kopie, nicht in der Datei)
        self.geloescht = 0.0                   # so alte Profile der Partner will der Mensch hier nicht
        try:
            p = json.loads(datei.read_text())
            self.geloescht = float(p.get("geloescht") or 0)
            if p.get("modell") == KATALOG[MODELL][0].sha256 and len(p["vektor"]) > 10:
                self.profil = p
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            pass

    @staticmethod
    def verfuegbar() -> bool:
        return importlib.util.find_spec("sherpa_onnx") is not None

    @property
    def eingerichtet(self) -> bool:
        return self.profil is not None

    def eigenes(self) -> dict | None:
        """Das hier eingesprochene Profil (für die Partner)."""
        return self.profil if self.profil and not self.profil.get("von") else None

    async def vom_verbund(self, profile: list[dict]) -> bool:
        """Ohne eigenes Profil das neueste eines Partners benutzen; ist keines mehr da, gilt auch hier keines mehr. Erst wenn das
        Modell wirklich da ist – ein Vergleich, der nicht läuft, ließe nichts mehr durch. Rückgabe: geändert?"""
        if self.eigenes():
            return False
        neu = next((p for p in profile if p["modell"] == KATALOG[MODELL][0].sha256 and p["angelegt"] > self.geloescht), None)
        if neu == self.profil:
            return False
        if neu:
            if not self.verfuegbar():
                return False
            try:
                await self.modelle.sicherstellen(MODELL)
            except Exception as exc:  # noqa: BLE001 – Download; der nächste Abgleich versucht es wieder
                log.warning("Stimmprofil von %s noch nicht übernommen: %s", neu["von"], exc)
                return False
            if self.eigenes():                 # inzwischen hier eingesprochen
                return False
            log.info("Stimmprofil von %s übernommen", neu["von"])
        self.profil, self.fehler = neu, ""
        return True

    def status(self) -> dict:
        fremd = time.monotonic() - self.fremd_zeit if self.fremd_zeit else None
        return {"eingerichtet": self.eingerichtet, "angelegt": (self.profil or {}).get("angelegt"),
                "von": (self.profil or {}).get("von") or "", "installiert": self.verfuegbar(),
                "fehler": self.fehler, "fremd_vor_s": round(fremd, 1) if fremd is not None and fremd < 60 else None}

    async def _fragen(self, daten: dict) -> dict:
        if not self.verfuegbar():
            raise SprecherFehler("sherpa-onnx ist nicht installiert (Image neu bauen oder Aktualisierung abwarten)")
        try:
            await self.modelle.sicherstellen(MODELL)
            return await self.worker.anfrage(daten)
        except Exception as exc:  # noqa: BLE001 – Download, Hilfsprozess
            raise SprecherFehler(f"Stimmvergleich nicht möglich: {exc}") from exc

    async def vorwaermen(self):
        """Modell laden, bevor der erste Satz wartet."""
        if self.eingerichtet and not self.worker.laeuft:
            try:
                await self._fragen({"pcm": base64.b64encode(bytes(RATE)).decode(), "profil": self.profil["vektor"]})
            except SprecherFehler as exc:
                self.fehler = str(exc)

    async def pruefen(self, pcm: bytes, grenze: float) -> Urteil:
        """Wem gehört die Aufnahme? Nur mit Profil aufrufen."""
        sprache = await asyncio.to_thread(nur_stimme, pcm)
        dauer = len(sprache) / (RATE * 2)
        if not sprache:
            return Urteil(False, 0.0, b"", 0.0)
        if dauer < KURZ_S:
            grenze -= KURZ_NACHLASS
        try:
            teile = (await self._fragen({"pcm": base64.b64encode(sprache).decode(), "profil": self.profil["vektor"],
                                         "grenze": grenze}))["teile"]
        except SprecherFehler as exc:
            self.fehler = str(exc)
            raise
        self.fehler = ""
        wert = max((t[2] for t in teile), default=0.0)
        stellen = eigene_stellen(teile, len(sprache) // 2, grenze) if wert >= grenze else []
        eigen = b"".join(sprache[a * 2:e * 2] for a, e in stellen)
        if len(teile) > 1 and len(eigen) < SCHNIPSEL_S * RATE * 2:
            eigen = b""
        if not eigen:
            self.fremd_zeit = time.monotonic()
        return Urteil(bool(eigen), wert, eigen, round(dauer, 2), round(dauer - len(eigen) / (RATE * 2), 2))

    async def anlernen(self, pcm: bytes) -> dict:
        sprache = await asyncio.to_thread(nur_stimme, pcm)
        dauer = len(sprache) / (RATE * 2)
        if dauer < ANLERNEN_MIN_S:
            raise SprecherFehler(f"Zu wenig gehört: {dauer:.0f} s Sprache, nötig sind {ANLERNEN_MIN_S:.0f} s. Bitte den ganzen Text vorlesen.")
        r = await self._fragen({"pcm": base64.b64encode(sprache).decode(), "anlernen": True})
        if r["gleich"] < EINHEITLICH_MIN:
            raise SprecherFehler("In der Aufnahme waren verschiedene Stimmen zu hören. Bitte Ton im Hintergrund ausschalten und noch einmal.")
        profil = {"vektor": r["profil"], "modell": KATALOG[MODELL][0].sha256, "angelegt": time.time(), "sprache_s": round(dauer, 1)}
        self._schreiben(profil)
        self.profil, self.fehler = profil, ""
        return {"sprache_s": profil["sprache_s"], "gleich": r["gleich"]}

    def _schreiben(self, daten: dict):
        self.datei.parent.mkdir(parents=True, exist_ok=True)
        neu = self.datei.with_suffix(".neu")
        neu.unlink(missing_ok=True)
        with os.fdopen(os.open(neu, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as fh:
            json.dump(daten, fh)
        neu.replace(self.datei)

    def loeschen(self):
        """Danach hört das Mikrofon auf alle – auch das Profil eines Partners kommt nicht zurück, außer er wird neu eingesprochen."""
        self.geloescht = time.time()
        self._schreiben({"geloescht": self.geloescht})
        self.profil, self.fehler = None, ""

    async def stop(self):
        await self.worker.stop()
