"""Anordnung der Weboberfläche (0.11.76): Reihenfolge der Dashboard-Kacheln und volle Fensterbreite.

Der Mensch zieht Kacheln an ihren Griff; die Oberfläche speichert die neue Reihenfolge hier (``data/oberflaeche.json``),
damit beim nächsten Öffnen dasselbe Bild erscheint – in jedem Browser. Im Verbund zeigt jede Installation dasselbe:
Der Abgleich (``controller/abgleich.py``) bringt die Anordnung des Partners mit, die jüngere gilt (``uebernehmen``).
Übernommenes geht beim nächsten Abgleich zwar wieder hinaus, ist dort aber nicht jünger – es schaukelt sich nichts auf.
"""

from __future__ import annotations

import json
import math
import os
import re
import threading
import time
from pathlib import Path

LISTEN = ("karten", "bereiche", "diagramme")       # Kacheln oben, Container darunter, Diagramme der Messgrößen
EINTRAEGE_MAX = 60
KENNUNG = re.compile(r"[^\x00-\x1f]{1,80}")       # IDs der Elemente bzw. Titel der Diagramme
NAME_MAX = 80


def pruefen(wert) -> dict | None:
    """Eine Anordnung in verlässlicher Form (auch für Werte vom Partner) – ``None``, wenn sie unbrauchbar ist."""
    if not isinstance(wert, dict):
        return None
    out = {}
    for liste in LISTEN:
        x = wert.get(liste, [])
        if not isinstance(x, list) or len(x) > EINTRAEGE_MAX or not all(isinstance(k, str) and KENNUNG.fullmatch(k) for k in x):
            return None
        out[liste] = list(dict.fromkeys(x))
    out["breit"] = wert.get("breit") is True
    g = wert.get("geaendert")
    if not isinstance(g, (int, float)) or isinstance(g, bool) or not math.isfinite(g) or g <= 0:
        return None
    out["geaendert"] = min(float(g), time.time())
    out["von"] = str(wert.get("von") or "")[:NAME_MAX]
    return out


class Anordnung:
    def __init__(self, data_dir: Path):
        self.pfad = Path(data_dir) / "oberflaeche.json"
        self._lock = threading.Lock()
        try:
            self._wert = pruefen(json.loads(self.pfad.read_text()))
        except (OSError, ValueError):
            self._wert = None

    def lesen(self) -> dict | None:
        """Die gespeicherte Anordnung oder ``None`` (= Werksanordnung, normale Breite)."""
        with self._lock:
            return dict(self._wert) if self._wert else None

    def _schreiben(self, wert: dict):
        tmp = self.pfad.with_suffix(".tmp")
        tmp.write_text(json.dumps(wert, ensure_ascii=False))
        os.replace(tmp, self.pfad)
        self._wert = wert

    def setzen(self, params: dict, von: str = "") -> dict:
        """Vom Menschen: nur die übergebenen Teile ändern (``karten``, ``bereiche``, ``diagramme``, ``breit``);
        ``zuruecksetzen`` stellt die Werksreihenfolge wieder her (die Breite bleibt)."""
        with self._lock:
            alt = self._wert or {liste: [] for liste in LISTEN} | {"breit": False}
            neu = {k: alt[k] for k in (*LISTEN, "breit")}
            if params.get("zuruecksetzen"):
                neu.update({liste: [] for liste in LISTEN})
            for liste in LISTEN:
                if liste in params:
                    neu[liste] = params[liste]
            if "breit" in params:
                if not isinstance(params["breit"], bool):
                    raise ValueError("breit muss true oder false sein")
                neu["breit"] = params["breit"]
            # Streng genommen jünger als alles Bisherige – auch wenn die Uhr eines Partners etwas vorging
            neu.update(geaendert=max(time.time(), (self._wert or {}).get("geaendert", 0) + 0.001), von=von)
            geprueft = pruefen(neu)
            if geprueft is None:
                raise ValueError(f"ungültige Anordnung (Listen aus höchstens {EINTRAEGE_MAX} Texten, je 1–80 Zeichen)")
            self._schreiben(geprueft)
            return dict(geprueft)

    def uebernehmen(self, wert) -> bool:
        """Anordnung eines Partners: gilt, wenn sie jünger ist als die eigene. Rückgabe: übernommen?"""
        wert = pruefen(wert)
        if wert is None:
            return False
        with self._lock:
            if self._wert and wert["geaendert"] <= self._wert["geaendert"]:
                return False
            self._schreiben(wert)
            return True
