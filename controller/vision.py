"""Bildanalyse ohne LLM: Personen und Gesichter finden, Gesichtsmerkmale bestimmen (OpenCV).

Die Rechenarbeit macht ein Hilfsprozess (``vision_worker``). Wiedererkennen, Namen und Anwesenheit
sind Sache der Skripte (``examples/anwesenheit``) – der Controller liefert nur die Messwerte.
"""

from __future__ import annotations

import base64
import importlib.util
from dataclasses import dataclass

from .modelle import Modelle
from .worker import Worker, WorkerFehler


@dataclass
class VisionConfig:
    aktiv: bool = False


class VisionFehler(Exception):
    pass


class Vision:
    def __init__(self, cfg: VisionConfig, modelle: Modelle):
        self.cfg = cfg
        self.modelle = modelle
        self.worker = Worker("controller.vision_worker", [str(modelle.pfad("vision"))], leerlauf_s=300,
                             timeout_s=60, name="Bildanalyse")
        self.analysen = 0
        self.letzte_ms = 0

    @staticmethod
    def verfuegbar() -> bool:
        return importlib.util.find_spec("cv2") is not None

    def status(self) -> dict:
        return {"aktiv": self.cfg.aktiv, "installiert": self.verfuegbar(), "geladen": self.worker.laeuft,
                "modell_vorhanden": self.modelle.vorhanden("vision"), "analysen": self.analysen,
                "letzte_ms": self.letzte_ms, "fehler": self.worker.fehler or self.modelle.zustand.get("vision", "")}

    async def analysieren(self, jpeg: bytes, personen: bool = True, gesichter: bool = True) -> dict:
        if not self.cfg.aktiv:
            raise VisionFehler("Bildanalyse ist nicht aktiviert")
        if not self.verfuegbar():
            raise VisionFehler("OpenCV ist nicht installiert (Image neu bauen oder Aktualisierung abwarten)")
        try:
            await self.modelle.sicherstellen("vision")
            out = await self.worker.anfrage({"jpeg_base64": base64.b64encode(jpeg).decode(),
                                             "personen": personen, "gesichter": gesichter})
        except WorkerFehler as exc:
            raise VisionFehler(f"Bildanalyse fehlgeschlagen: {exc}") from exc
        except Exception as exc:  # noqa: BLE001 – z. B. Modell-Download
            raise VisionFehler(f"Bildanalyse nicht verfügbar: {exc}") from exc
        self.analysen += 1
        self.letzte_ms = out.get("dauer_ms", 0)
        return out

    async def stop(self):
        await self.worker.stop()
