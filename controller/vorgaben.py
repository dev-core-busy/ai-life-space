"""Vorgaben: dauerhafte Verhaltensanweisungen des Menschen an den Geist.

Sie liegen im geteilten Gedächtnis unter ``vorgabe:<id>``, damit jedes Skript sie lesen kann
(``kognition.vorgaben``), schreiben darf sie aber nur der Controller: der Mensch über die Oberfläche,
der Geist nur durch eine Meldung, die sich auf eine wirklich gesagte bzw. geschriebene Nachricht des
Menschen stützt. So kann sich kein Skript Regeln ausdenken, die dann als Wunsch des Menschen gelten.
Entfernen archiviert (``archiv:vorgabe:<id>``), nichts wird gelöscht.
"""

from __future__ import annotations

import re
import time
import uuid
from collections import deque

from .store import SHARED

PREFIX = "vorgabe:"
ARCHIV = "archiv:vorgabe:"
TEXT_MAX = 500
AKTIV_MAX = 100              # mehr aktive Vorgaben passen nicht sinnvoll in jeden Prompt
GEMELDET_PRO_TAG = 10        # aus dem Gespräch erkannte Vorgaben je Tag – Schutz vor Rückkopplungsschleifen
NACHRICHT_FENSTER_S = 3600   # so lange darf sich eine Meldung auf eine Nachricht des Menschen stützen
NACHRICHTEN_MERKEN = 50


class VorgabeFehler(ValueError):
    pass


def geschuetzt(key) -> bool:
    """Schlüssel, die Skripte im geteilten Gedächtnis nicht schreiben oder löschen dürfen."""
    return isinstance(key, str) and (key.startswith(PREFIX) or key.startswith(ARCHIV))


def _norm(text: str) -> str:
    return " ".join(re.sub(r"[^\wäöüß]+", " ", str(text or "").lower()).split())


class Vorgaben:
    def __init__(self, store):
        self.store = store
        self._nachrichten: deque = deque(maxlen=NACHRICHTEN_MERKEN)    # (zeit, normalisierter Text)

    # ------------------------------------------------------------------ Nachrichten des Menschen
    def nachricht_merken(self, text: str, zeit: float | None = None):
        n = _norm(text)
        if n:
            self._nachrichten.append((time.time() if zeit is None else zeit, n))

    def _vom_menschen(self, nachricht: str) -> bool:
        n = _norm(nachricht)
        if len(n) < 4:
            return False
        grenze = time.time() - NACHRICHT_FENSTER_S
        # Sprache wird gebündelt bzw. ohne Weckwort weitergegeben: Enthaltensein in beide Richtungen genügt
        return any(t >= grenze and (n in m or (len(m) >= 4 and m in n)) for t, m in self._nachrichten)

    # ------------------------------------------------------------------ Lesen
    def _alle(self) -> list[dict]:
        out = []
        for k in self.store.mem_keys(SHARED, PREFIX):
            v = self.store.mem_get(SHARED, k)
            if isinstance(v, dict) and isinstance(v.get("text"), str):
                out.append({**v, "id": k[len(PREFIX):], "aktiv": v.get("aktiv") is not False})
        return out

    def liste(self, suche: str = "") -> list[dict]:
        s = str(suche or "").strip().lower()
        out = [v for v in self._alle()
               if not s or s in " ".join(str(v.get(f) or "") for f in ("text", "nachricht")).lower()]
        zeit = lambda v: v.get("erstellt") if isinstance(v.get("erstellt"), (int, float)) else 0  # noqa: E731
        return sorted(out, key=lambda v: (not v["aktiv"], -zeit(v)))

    # ------------------------------------------------------------------ Schreiben
    def _text(self, text) -> str:
        t = " ".join(str(text or "").split())[:TEXT_MAX]
        if not t:
            raise VorgabeFehler("Text der Vorgabe fehlt")
        return t

    def _aktiv_zahl(self) -> int:
        return sum(v["aktiv"] for v in self._alle())

    def _doppelt(self, text: str) -> dict | None:
        n = _norm(text)
        return next((v for v in self._alle() if v["aktiv"] and _norm(v["text"]) == n), None)

    def anlegen(self, text, *, quelle: str, nachricht: str = "", von: str = "", ersetzt: str = "") -> dict:
        text = self._text(text)
        if (gleich := self._doppelt(text)):
            return {**gleich, "neu": False}
        alt = self.store.mem_get(SHARED, PREFIX + ersetzt) if ersetzt else None
        if not (isinstance(alt, dict) and alt.get("aktiv") is not False) and self._aktiv_zahl() >= AKTIV_MAX:
            raise VorgabeFehler(f"Schon {AKTIV_MAX} aktive Vorgaben – erst eine abschalten oder entfernen")
        vid = uuid.uuid4().hex[:10]
        jetzt = time.time()
        v = {"text": text, "aktiv": True, "erstellt": jetzt, "geaendert": jetzt, "quelle": quelle,
             "nachricht": str(nachricht or "")[:TEXT_MAX], "von": str(von or "")[:60]}
        if isinstance(alt, dict):
            v["ersetzt"] = ersetzt
            self.store.mem_set(SHARED, PREFIX + ersetzt, {**alt, "aktiv": False, "ersetzt_durch": vid, "geaendert": jetzt})
        self.store.mem_set(SHARED, PREFIX + vid, v)
        return {**v, "id": vid, "neu": True}

    def melden(self, text, nachricht, *, von: str, ersetzt: str = "") -> dict:
        """Vom Geist im Gespräch erkannt: nur mit einer echten Nachricht des Menschen als Beleg."""
        if not self._vom_menschen(str(nachricht or "")):
            raise VorgabeFehler("Keine passende Nachricht des Menschen in der letzten Stunde – Vorgaben gibt nur der Mensch")
        heute = time.strftime("%Y-%m-%d")
        if self.store.mem_get(SHARED, f"metrik:vorgaben:{heute}", 0) >= GEMELDET_PRO_TAG and not self._doppelt(str(text)):
            raise VorgabeFehler(f"Heute schon {GEMELDET_PRO_TAG} Vorgaben aus dem Gespräch übernommen")
        ergebnis = self.anlegen(text, quelle="gespraech", nachricht=nachricht, von=von, ersetzt=str(ersetzt or ""))
        if ergebnis.get("neu"):
            self.store.mem_incr(SHARED, f"metrik:vorgaben:{heute}", 1, None)
        return ergebnis

    def aendern(self, vid: str, *, text=None, aktiv=None) -> dict:
        key = PREFIX + str(vid or "")
        v = self.store.mem_get(SHARED, key)
        if not isinstance(v, dict):
            raise VorgabeFehler("Vorgabe nicht gefunden")
        if aktiv is True and v.get("aktiv") is False and self._aktiv_zahl() >= AKTIV_MAX:
            raise VorgabeFehler(f"Schon {AKTIV_MAX} aktive Vorgaben")
        if text is not None:
            v["text"] = self._text(text)
        if aktiv is not None:
            v["aktiv"] = bool(aktiv)
        v["geaendert"] = time.time()
        self.store.mem_set(SHARED, key, v)
        return {**v, "id": str(vid)}

    def entfernen(self, vid: str) -> dict:
        key = PREFIX + str(vid or "")
        v = self.store.mem_get(SHARED, key)
        if not isinstance(v, dict):
            raise VorgabeFehler("Vorgabe nicht gefunden")
        self.store.mem_set(SHARED, ARCHIV + str(vid), {**v, "aktiv": False, "entfernt": time.time()})
        self.store.mem_delete(SHARED, key)
        return {"archiviert": True}
