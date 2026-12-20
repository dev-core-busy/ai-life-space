"""Semantische Suche im Gedächtnis: Text-Einbettungen mit einem lokalen Modell (multilingual-e5-small, int8-ONNX).

Das aktive LLM bietet keine Einbettungen an (``/embeddings`` → 404); deshalb rechnet sie – wie Bildanalyse und
Spracherkennung – ein lokales Modell aus dem festen Katalog (``modelle.KATALOG["einbettung"]``) in einem
Hilfsprozess. Das kostet keine Tokens und läuft offline.

* ``schleife`` hält die Vektoren aktuell: Einträge mit ``EINBETTEN``-Präfix bekommen einen Vektor, sobald sich ihr
  Text ändert (Prüfsumme – Zugriffe ändern nur ``updated``). Fehlt das Modell, wird es im Hintergrund geladen.
* ``mischen`` verbindet Stichwort- (BM25) und Vektorsuche per Reciprocal Rank Fusion: Was beide finden, steht oben;
  was nur die Vektorsuche findet (gleiche Bedeutung, andere Wörter), kommt trotzdem in die Auswahl.
* Ist das Modell (noch) nicht da oder gestört, bleibt es bei BM25 – die Suche fällt nie aus.
"""

from __future__ import annotations

import asyncio
import importlib.util
import logging
from typing import Callable

import numpy as np

from .modelle import Modelle
from .store import SHARED, SPIEGEL, Store
from .worker import Worker, WorkerFehler

log = logging.getLogger(__name__)

MODELL = "multilingual-e5-small-int8"
EINBETTEN = ("ep:", "einsicht:")      # Erinnerungen und Einsichten des geteilten Gedächtnisses
STAPEL = 16
JE_RUNDE = 256                        # je Durchlauf, dann Pause: ~25 s Rechenzeit je Minute auf der
                                      # Docker-VM (ca. 12 Texte/s) – das erste Nachholen dauert entsprechend
PAUSE_S = 60
LADEN_WIEDERHOLEN_S = 3600
RRF_K = 60


def mischen(bm25: list[dict], vektor: list[tuple[str, float]], werte: Callable[[str], object],
            limit: int) -> list[dict]:
    """Reciprocal Rank Fusion: ``treffer`` = Σ 1/(RRF_K + Rang) über beide Listen. Bei einer Suche über mehrere Bereiche
    (BM25-Treffer mit ``ns``) sind die Schlüssel der Vektorliste Paare (ns, key)."""
    punkte: dict = {}
    eintrag: dict = {}
    for rang, t in enumerate(bm25, 1):
        ort = (t["ns"], t["key"]) if "ns" in t else t["key"]
        punkte[ort] = punkte.get(ort, 0.0) + 1 / (RRF_K + rang)
        eintrag[ort] = {"key": t["key"], "value": t["value"], "bm25": t["treffer"], **({"ns": t["ns"]} if "ns" in t else {})}
    for rang, (key, aehnlich) in enumerate(vektor, 1):
        if key not in eintrag:
            wert = werte(key)
            if wert is None:
                continue
            eintrag[key] = {"key": key[1], "ns": key[0], "value": wert} if isinstance(key, tuple) else {"key": key, "value": wert}
        punkte[key] = punkte.get(key, 0.0) + 1 / (RRF_K + rang)
        eintrag[key]["aehnlichkeit"] = round(aehnlich, 4)
    beste = sorted(punkte, key=lambda k: -punkte[k])[:max(1, int(limit))]
    return [{**eintrag[k], "treffer": round(punkte[k] * 1000, 4)} for k in beste]


class Einbettung:
    def __init__(self, store: Store, modelle: Modelle, aktiv: Callable[[], bool]):
        self.store, self.modelle, self.aktiv = store, modelle, aktiv
        self.worker = Worker("controller.einbettung_worker", [str(modelle.pfad("einbettung"))], leerlauf_s=600,
                             timeout_s=120, name="Einbettung")
        self.fehler = ""
        self.eingebettet = 0          # seit dem Start
        self._laden_nach = 0.0

    @staticmethod
    def verfuegbar() -> bool:
        return all(importlib.util.find_spec(m) is not None for m in ("onnxruntime", "tokenizers"))

    def bereit(self) -> bool:
        return self.aktiv() and self.verfuegbar() and self.modelle.vorhanden("einbettung")

    def status(self) -> dict:
        return {"aktiv": self.aktiv(), "installiert": self.verfuegbar(), "modell": MODELL,
                "modell_vorhanden": self.modelle.vorhanden("einbettung"), "geladen": self.worker.laeuft,
                "vektoren": self.store.emb_anzahl(SHARED, MODELL), "eingebettet": self.eingebettet,
                "fehler": self.fehler or self.worker.fehler or self.modelle.zustand.get("einbettung", "")}

    async def vektoren(self, texte: list[str], art: str) -> np.ndarray:
        out = await self.worker.anfrage({"texte": texte, "art": art})
        return np.asarray(out["vektoren"], dtype=np.float32)

    async def anfrage(self, text: str) -> np.ndarray | None:
        """Vektor einer Suchanfrage – ``None``, wenn die semantische Suche gerade nicht geht (dann nur BM25)."""
        if not self.bereit() or not str(text or "").strip():
            return None
        try:
            return (await self.vektoren([str(text)[:2000]], "query"))[0]
        except (WorkerFehler, KeyError, ValueError) as exc:
            self.fehler = f"Suchanfrage nicht eingebettet: {exc}"[:300]
            return None

    async def suchen(self, ns: str | list[str], query: str, limit: int, praefix: str, bm25: list[dict]) -> list[dict] | None:
        """Gemischte Trefferliste – ``None``, wenn nur BM25 möglich ist. ``ns`` als Liste: gemeinsam bewertet (mit ``mem_search``)."""
        if (ns if isinstance(ns, str) else ns[0]) != SHARED or not (praefix or "").startswith(EINBETTEN):
            return None                       # Vektoren gibt es nur für Erinnerungen und Einsichten
        frage = await self.anfrage(query)
        if frage is None:
            return None
        if not isinstance(ns, str):
            vektor = sorted((((b, k), a) for b in ns for k, a in self.store.emb_suche(b, praefix, MODELL, frage, max(30, limit))),
                            key=lambda x: -x[1])[:max(30, limit)]
            return mischen(bm25, vektor, lambda o: self.store.mem_get(*o), limit)
        vektor = self.store.emb_suche(ns, praefix, MODELL, frage, max(30, limit))
        return mischen(bm25, vektor, lambda k: self.store.mem_get(ns, k), limit)

    async def runde(self) -> int:
        """Ein Durchlauf: fehlende Vektoren berechnen (höchstens ``JE_RUNDE``). Gibt die Anzahl zurück."""
        fertig = 0
        bereiche = [SHARED, *(SPIEGEL + z["name"].lower() for z in self.store.zeiger_alle())]   # eigenes zuerst, dann das der Partner
        while fertig < JE_RUNDE and bereiche:
            offen = await asyncio.to_thread(self.store.emb_offen, bereiche[0], EINBETTEN, MODELL, STAPEL)
            if not offen:
                bereiche.pop(0)
                continue
            v = await self.vektoren([text for _, text, _ in offen], "passage")
            await asyncio.to_thread(self.store.emb_setzen, bereiche[0], MODELL,
                                    [(key, summe, v[i]) for i, (key, _, summe) in enumerate(offen)])
            fertig += len(offen)
            self.eingebettet += len(offen)
            await asyncio.sleep(0.2)
        return fertig

    async def schleife(self):
        loop = asyncio.get_running_loop()
        while True:
            try:
                if self.aktiv() and self.verfuegbar():
                    if not self.modelle.vorhanden("einbettung"):
                        if loop.time() >= self._laden_nach:
                            self._laden_nach = loop.time() + LADEN_WIEDERHOLEN_S
                            await self.modelle.sicherstellen("einbettung")
                    if self.modelle.vorhanden("einbettung"):
                        if (n := await self.runde()):
                            log.info("Einbettung: %d Einträge neu eingebettet", n)
                        self.fehler = ""
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 – die Suche fällt dann auf BM25 zurück, nie der Controller aus
                self.fehler = f"{type(exc).__name__}: {exc}"[:300]
                log.warning("Einbettung: %s", self.fehler)
            await asyncio.sleep(PAUSE_S)

    async def stop(self):
        await self.worker.stop()
