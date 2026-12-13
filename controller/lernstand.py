"""Lernstände: Schnappschüsse des Gedächtnisses der Skripte zu den Commits von life-space/.

Das Gelernte (Gewichte der Aufmerksamkeit, Kalibrierung, Einsichten, Ziele, Selbstbild, Metriken …)
liegt nicht in Dateien, sondern in der Tabelle ``memory`` von ``data/lifespace.sqlite``. Git
erfasst es deshalb nicht. Zu jedem manuellen Commit legt der Controller hier eine Kopie dieser
Tabelle ab (``data/lernstaende/<commit>.sqlite``); ein Rollback kann sie auf Wunsch
wiederherstellen. Der Stand vor einer Wiederherstellung wird vorher gesichert
(``vor-rollback-<zeit>.sqlite``). Alle Sicherungen werden nach ``AUFBEWAHRUNG_S`` (30 Tage)
lokal gelöscht (``aufraeumen``, stündlich aus dem Zeitplan des Controllers).

Dialog, Zeitreihen, Herkunft und Optimierungshistorie bleiben bewusst unberührt: Sie sind
Verlauf, kein Lernstand.
"""

from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path

from .store import Store

AUFBEWAHRUNG_S = 30 * 86400
_HASH = re.compile(r"^[0-9a-f]{40}$")


class LernstandError(Exception):
    pass


class Lernstaende:
    def __init__(self, store: Store, verzeichnis: Path):
        self.store = store
        self.verzeichnis = verzeichnis
        self._letzter = verzeichnis / "letzter.json"

    def pfad(self, commit: str) -> Path:
        if not _HASH.match(commit or ""):
            raise LernstandError(f"Ungültige Commit-Kennung: {commit!r}")
        return self.verzeichnis / f"{commit}.sqlite"

    def hat(self, commit: str) -> bool:
        try:
            return self.pfad(commit).is_file()
        except LernstandError:
            return False

    def geaendert(self) -> bool:
        """Hat sich das Gedächtnis seit dem letzten Schnappschuss verändert?"""
        try:
            alt = json.loads(self._letzter.read_text())
        except (OSError, ValueError):
            alt = None
        if alt is None:
            return self.store.mem_kennung()["eintraege"] > 0
        return alt != self.store.mem_kennung()

    def vorbereiten(self) -> tuple[Path, dict]:
        """Schnappschuss in eine temporäre Datei; erst ``festlegen`` ordnet ihn einem Commit zu."""
        self.verzeichnis.mkdir(parents=True, exist_ok=True)
        tmp = self.verzeichnis / f".neu-{os.getpid()}-{time.monotonic_ns()}.sqlite"
        kennung = self.store.mem_exportieren(tmp)
        return tmp, kennung

    def festlegen(self, tmp: Path, kennung: dict, commit: str) -> dict:
        ziel = self.pfad(commit)
        os.replace(tmp, ziel)
        tmp_k = self._letzter.with_suffix(".tmp")
        tmp_k.write_text(json.dumps(kennung))
        os.replace(tmp_k, self._letzter)
        return {"eintraege": kennung["eintraege"], "bytes": ziel.stat().st_size}

    def aufraeumen(self, max_alter_s: float = AUFBEWAHRUNG_S, jetzt: float | None = None) -> list[str]:
        """Löscht Lernstände (auch ``vor-rollback-*`` und liegengebliebene Zwischendateien),
        die älter als ``max_alter_s`` sind. ``letzter.json`` bleibt."""
        grenze = (jetzt or time.time()) - max_alter_s
        geloescht = []
        for f in self.verzeichnis.glob("*.sqlite"):
            try:
                if f.is_file() and f.stat().st_mtime < grenze:
                    f.unlink()
                    geloescht.append(f.name)
            except OSError:
                continue
        return geloescht

    @staticmethod
    def verwerfen(tmp: Path):
        tmp.unlink(missing_ok=True)

    def wiederherstellen(self, commit: str) -> dict:
        quelle = self.pfad(commit)
        if not quelle.is_file():
            raise LernstandError(f"Zu Commit {commit[:10]} gibt es keinen Lernstand")
        stempel, i = time.strftime("%Y%m%d-%H%M%S"), 0
        vorher = self.verzeichnis / f"vor-rollback-{stempel}.sqlite"
        while vorher.exists():              # nie eine frühere Sicherung überschreiben
            i += 1
            vorher = self.verzeichnis / f"vor-rollback-{stempel}-{i}.sqlite"
        self.store.mem_exportieren(vorher)
        n = self.store.mem_importieren(quelle)
        tmp_k = self._letzter.with_suffix(".tmp")
        tmp_k.write_text(json.dumps(self.store.mem_kennung()))
        os.replace(tmp_k, self._letzter)
        return {"eintraege": n, "vorher_gesichert": vorher.name}

