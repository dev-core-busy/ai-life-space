"""Wer nutzt einen Dienst (LLM, Internet) gerade, und wofür? Für das pulsierende Symbol in der Kopfzeile und seine
Kurzfassung beim Darüberfahren. Nur im Arbeitsspeicher; keine Inhalte von LLM-Aufrufen."""

from __future__ import annotations

import time
from contextlib import contextmanager

ANZEIGE_S = 3.0            # so lange gilt ein beendeter Aufruf noch als Nutzung (Live-Status alle 2 s)
WAS_MAX = 60
LISTE_MAX = 10


def kurz(text, laenge: int = WAS_MAX) -> str:
    """Eine Zeile, höchstens ``laenge`` Zeichen."""
    t = " ".join(str(text or "").split())
    return t if len(t) <= laenge else t[:laenge - 1].rstrip() + "…"


class Nutzung:
    def __init__(self):
        self._laufend: list[dict] = []
        self._zuletzt: dict | None = None

    @contextmanager
    def lauf(self, wer: str | None, was: str = ""):
        """``wer``: Skriptname (ohne Zusatz nach „@“) oder Teil des Controllers."""
        eintrag = {"wer": kurz((wer or "Controller").split("@")[0], 40), "was": was, "seit": time.time()}
        self._laufend.append(eintrag)
        try:
            yield
        finally:
            # nach Identität entfernen: zwei gleichzeitige Aufrufe können gleich aussehen
            self._laufend = [e for e in self._laufend if e is not eintrag]
            self._zuletzt = {**eintrag, "ende": time.time()}

    @property
    def anzahl(self) -> int:
        return len(self._laufend)

    def _frisch(self) -> dict | None:
        z = self._zuletzt
        return z if z and time.time() - z["ende"] < ANZEIGE_S else None

    def aktiv(self) -> bool:
        return bool(self._laufend or self._frisch())

    def stand(self) -> dict:
        """Dauern statt Zeitpunkten: Die Uhr des Browsers kann anders gehen."""
        jetzt, z = time.time(), self._frisch()
        return {"anzahl": self.anzahl,
                "laufend": [{"wer": e["wer"], "was": e["was"], "dauer_s": max(0, round(jetzt - e["seit"]))}
                            for e in self._laufend[:LISTE_MAX]],
                "zuletzt": {"wer": z["wer"], "was": z["was"], "dauer_s": max(0, round(z["ende"] - z["seit"]))} if z else None}
