"""Kalibrierung der eigenen Gewissheit (Metakognition, Indikator HOT-2).

Liegt im schreibgeschützten SDK, damit die Kennzahl von keinem Skript geschönt werden kann.

Ein Sprachmodell schätzt seine Sicherheit oft falsch ein – mal zu hoch, mal (etwa mit „als KI
kann ich das nicht wissen“) zu niedrig. Das System lernt deshalb aus der eigenen Bilanz, wie
verlässlich seine rohe Selbsteinschätzung ist: Für jede Quelle (Selbstprüfung, Dialog, Ziel) und
jede Gewissheitsstufe wird gezählt, wie oft es tatsächlich richtig lag. Die kalibrierte Gewissheit
ist diese Trefferquote, geglättet mit der Rohschätzung als Vorwissen.

Ehrlichkeit der Messung: Die kalibrierte Gewissheit wird VOR dem Ergebnis aus früheren Proben
berechnet (nie aus dem Ergebnis selbst). Der Brier-Score gilt für ein gleitendes Fenster der
letzten ``FENSTER`` Proben; der Brier-Score der Rohschätzung wird zum Vergleich mitgeführt.
"""

from __future__ import annotations

import time

from . import memory

SCHLUESSEL = "metrik:metakognition"
FENSTER = 100
STUFEN = 5                 # Gewissheitsstufen 0–0,2 … 0,8–1
VORWISSEN = 2.0            # Gewicht der Rohschätzung (in „Proben“)
MIN_GLEICHE_QUELLE = 3


def _stufe(p: float) -> int:
    return min(STUFEN - 1, int(max(0.0, min(1.0, p)) * STUFEN))


def _daten() -> dict:
    return memory.get(SCHLUESSEL, {}, geteilt=True) or {}


def kalibriert(p_roh: float, quelle: str) -> float:
    """Gewissheit nach der bisherigen Bilanz: Trefferquote früherer Proben derselben Stufe
    (bevorzugt derselben Quelle), geglättet mit der Rohschätzung."""
    p_roh = max(0.0, min(1.0, float(p_roh)))
    proben = _daten().get("proben") or []
    stufe = _stufe(p_roh)
    gleiche = [x for x in proben if x.get("q") == quelle and _stufe(x.get("r", 0)) == stufe]
    if len(gleiche) < MIN_GLEICHE_QUELLE:
        gleiche = [x for x in proben if _stufe(x.get("r", 0)) == stufe]
    treffer = sum(int(x.get("ok", 0)) for x in gleiche)
    return round((treffer + VORWISSEN * p_roh) / (len(gleiche) + VORWISSEN), 4)


def verbuche(p_roh: float, ok: bool, quelle: str, p_kal: float | None = None) -> dict:
    """Ergebnis einer Gewissheitsschätzung verbuchen. ``p_kal`` = vorher berechnete kalibrierte
    Gewissheit; fehlt sie, wird sie jetzt aus den bisherigen Proben (ohne diese) berechnet."""
    p_roh = max(0.0, min(1.0, float(p_roh)))
    if p_kal is None:
        p_kal = kalibriert(p_roh, quelle)
    m = _daten()
    m.pop("summe", None)                                   # Altlast: kumulierte Summe seit Beginn
    proben = (list(m.get("proben") or []) + [{"r": round(p_roh, 4), "k": round(float(p_kal), 4), "ok": int(bool(ok)),
                                             "q": str(quelle), "t": round(time.time())}])[-FENSTER:]
    n = len(proben)
    m.update({
        "proben": proben,
        "anzahl": n,
        "gesamt": int(m.get("gesamt", 0)) + 1,
        "brier": round(sum((x["k"] - x["ok"]) ** 2 for x in proben) / n, 4),
        "brier_roh": round(sum((x["r"] - x["ok"]) ** 2 for x in proben) / n, 4),
        "trefferquote": round(sum(x["ok"] for x in proben) / n, 3),
        "geaendert": time.time(),
    })
    memory.set(SCHLUESSEL, m, geteilt=True)
    return m
