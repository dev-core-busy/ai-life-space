"""Aufmerksamkeit – Attention Schema Theory (Graziano; Indikator AST-1), ohne LLM.

* Modelliert den eigenen Aufmerksamkeitszustand: aktueller Fokus (Typ des verbreiteten Inhalts),
  Verweildauer, Verlauf, erwarteter nächster Fokus.
* Vorhersage durch konkurrierende Strategien (bleibt beim Fokus, gelernte Übergänge, kurzfristig
  bzw. langfristig häufigster Fokus); es gilt die mit der besten jüngsten Trefferquote.
* Prüft die eigene Vorhersage bei jedem Broadcast (Trefferquote = Güte des Schemas, im selben
  Fenster wie der Verlauf, gegen den die Grundrate gemessen wird). Zustand übersteht Neustarts.
* Steuert die Aufmerksamkeit: Gewöhnung bei Festbeißen (gleicher Typ gewinnt zu oft), Rückkehr zu
  vernachlässigten Typen; veröffentlicht ``aufmerksamkeit.steuerung`` für den Arbeitsbereich.
* Der Zustand ist berichtbar (``selbst:aufmerksamkeit``) – Grundlage für Introspektion im Dialog.
"""

import threading
import time
from collections import Counter, defaultdict, deque

import lifespace
from lifespace import kognition as kg

uebergaenge: dict[str, Counter] = defaultdict(Counter)
haeufigkeit: Counter = Counter()
FENSTER = 30
verlauf: deque = deque(maxlen=FENSTER)
gewichte: dict[str, float] = {}
gewoehnung: dict[str, float] = {}
# Welcher Inhaltstyp welches Bedürfnis bedient (wie im Arbeitsbereich)
BEDARF = {"verbund": "kontakt", "dialog": "kontakt", "sprache": "kontakt","ziel": "kompetenz", "bild": "neugier", "lernen": "kompetenz",
          "gedanke": "neugier", "frage": "neugier", "erinnerung": "neugier", "metakognition": "gewissheit",
          "vorhersage": "gewissheit"}
treffer = deque(maxlen=FENSTER)
STRATEGIEN = ("bleiben", "uebergang", "kurz", "lang")
strategie_treffer: dict[str, deque] = {n: deque(maxlen=50) for n in STRATEGIEN}
strategie_vorhersage: dict[str, str | None] = {}
zustand = {"fokus": None, "seit": time.time(), "erwartet": None}
sperre = threading.RLock()       # broadcast (Zustell-Thread) und speichere (Haupt-Thread) teilen den Zustand


def lade():
    alt = kg.selbst("aufmerksamkeit_modell", {}) or {}
    for a, folgen in (alt.get("uebergaenge") or {}).items():
        uebergaenge[a].update(folgen)
    haeufigkeit.update(alt.get("haeufigkeit") or {})
    gewoehnung.update(alt.get("gewoehnung") or {})
    verlauf.extend(alt.get("verlauf") or [])
    treffer.extend(alt.get("treffer") or [])
    for n, t in (alt.get("strategie_treffer") or {}).items():
        if n in strategie_treffer:
            strategie_treffer[n].extend(t)


def speichere():
    with sperre:
        _speichere()


def _speichere():
    trefferquote = round(sum(treffer) / len(treffer), 3) if treffer else None
    kg.setze_selbst("aufmerksamkeit", {"fokus": zustand["fokus"], "seit": zustand["seit"],
                                        "verweildauer_s": time.time() - zustand["seit"], "erwartet": zustand["erwartet"],
                                        "trefferquote": trefferquote, "gewichte": gewichte, "verlauf": list(verlauf),
                                        "strategien": {n: round(sum(t) / len(t), 3) if t else None
                                                       for n, t in strategie_treffer.items()}})
    kg.setze_selbst("aufmerksamkeit_modell", {"uebergaenge": {a: dict(c) for a, c in uebergaenge.items()},
                                              "haeufigkeit": dict(haeufigkeit), "gewoehnung": gewoehnung,
                                              "verlauf": list(verlauf), "treffer": list(treffer),
                                              "strategie_treffer": {n: list(t) for n, t in strategie_treffer.items()}})
    if trefferquote is not None:
        m = kg.metrik("aufmerksamkeit")
        m.update({"trefferquote": trefferquote, "vorhersagen": len(treffer)})
        lifespace.memory.set("metrik:aufmerksamkeit", m, geteilt=True)


def steuere(typ: str):
    """Zustandsabhängige Aufmerksamkeit (GWT-4): Gewicht je Typ = Bedürfnislage × Gewöhnung.
    Gewöhnung an einen Dauerfokus, Erholung Richtung 1."""
    for t in list(gewoehnung):
        gewoehnung[t] = round(gewoehnung[t] + (1.0 - gewoehnung[t]) * 0.15, 3)
    letzte = list(verlauf)[-5:]
    if len(letzte) == 5 and all(t == typ for t in letzte):
        gewoehnung[typ] = round(max(0.3, gewoehnung.get(typ, 1.0) * 0.6), 3)
    bedarf = ((kg.selbst("antrieb", {}) or {}).get("bedarf") or {})
    gewichte.clear()
    for t, b in BEDARF.items():
        gewichte[t] = round((1.0 + 0.5 * float(bedarf.get(b, 0))) * gewoehnung.get(t, 1.0), 3)
    lifespace.events.publish("aufmerksamkeit.steuerung", {"gewichte": gewichte, "bedarf": bedarf})


def strategien(aktuell: str) -> dict[str, str]:
    """Vorschläge der einzelnen Strategien für den nächsten Fokus."""
    folgen = uebergaenge.get(aktuell) or Counter()
    kurz = Counter(list(verlauf)[-10:])
    return {"bleiben": aktuell,
            "uebergang": folgen.most_common(1)[0][0] if folgen else aktuell,
            "kurz": kurz.most_common(1)[0][0] if kurz else aktuell,
            "lang": haeufigkeit.most_common(1)[0][0] if haeufigkeit else aktuell}


def vorhersage(aktuell: str) -> str:
    """Nächster Fokus: Vorschlag der Strategie mit der besten jüngsten Trefferquote
    (bei Gleichstand in der Reihenfolge von STRATEGIEN; ohne Erfahrung zählt 0,5)."""
    strategie_vorhersage.clear()
    strategie_vorhersage.update(strategien(aktuell))
    beste = max(STRATEGIEN, key=lambda n: (sum(strategie_treffer[n]) / len(strategie_treffer[n])
                                           if strategie_treffer[n] else 0.5, -STRATEGIEN.index(n)))
    return strategie_vorhersage[beste]


def broadcast(ev):
    with sperre:
        _broadcast(ev)


def _broadcast(ev):
    typ = str((ev.get("data") or {}).get("typ") or "?")
    if zustand["erwartet"] is not None:
        treffer.append(int(zustand["erwartet"] == typ))
    for n, vorschlag in strategie_vorhersage.items():
        strategie_treffer[n].append(int(vorschlag == typ))
    if zustand["fokus"] is not None:
        uebergaenge[zustand["fokus"]][typ] += 1
    if typ != zustand["fokus"]:
        zustand.update({"fokus": typ, "seit": time.time()})
    verlauf.append(typ)
    haeufigkeit[typ] += 1
    zustand["erwartet"] = vorhersage(typ)
    steuere(typ)
    speichere()


def main():
    lade()
    lifespace.events.subscribe("ws.broadcast", broadcast)
    print("Aufmerksamkeitsmodell läuft.", flush=True)
    while True:
        time.sleep(60)
        try:
            speichere()
        except lifespace.LifespaceError as exc:
            print(f"Fehler: {exc}", flush=True)


if __name__ == "__main__":
    main()
