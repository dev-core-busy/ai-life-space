"""Aufmerksamkeit – Attention Schema Theory (Graziano; Indikator AST-1), ohne LLM.

* Modelliert den eigenen Aufmerksamkeitszustand: aktueller Fokus (Typ des verbreiteten Inhalts),
  Verweildauer, Verlauf, erwarteter nächster Fokus (gelernte Übergänge Typ → Typ).
* Prüft die eigene Vorhersage bei jedem Broadcast (Trefferquote = Güte des Schemas).
* Steuert die Aufmerksamkeit: Gewöhnung bei Festbeißen (gleicher Typ gewinnt zu oft), Rückkehr zu
  vernachlässigten Typen; veröffentlicht ``aufmerksamkeit.steuerung`` für den Arbeitsbereich.
* Der Zustand ist berichtbar (``selbst:aufmerksamkeit``) – Grundlage für Introspektion im Dialog.
"""

import time
from collections import Counter, defaultdict, deque

import lifespace
from lifespace import kognition as kg

uebergaenge: dict[str, Counter] = defaultdict(Counter)
haeufigkeit: Counter = Counter()
verlauf: deque = deque(maxlen=30)
gewichte: dict[str, float] = {}
gewoehnung: dict[str, float] = {}
# Welcher Inhaltstyp welches Bedürfnis bedient (wie im Arbeitsbereich)
BEDARF = {"dialog": "kontakt", "sprache": "kontakt", "ziel": "kompetenz", "bild": "neugier", "lernen": "kompetenz",
          "gedanke": "neugier", "frage": "neugier", "erinnerung": "neugier", "metakognition": "gewissheit",
          "vorhersage": "gewissheit"}
treffer = deque(maxlen=100)
zustand = {"fokus": None, "seit": time.time(), "erwartet": None}


def lade():
    alt = kg.selbst("aufmerksamkeit_modell", {}) or {}
    for a, folgen in (alt.get("uebergaenge") or {}).items():
        uebergaenge[a].update(folgen)
    haeufigkeit.update(alt.get("haeufigkeit") or {})
    gewoehnung.update(alt.get("gewoehnung") or {})


def speichere():
    trefferquote = round(sum(treffer) / len(treffer), 3) if treffer else None
    kg.setze_selbst("aufmerksamkeit", {"fokus": zustand["fokus"], "seit": zustand["seit"],
                                        "verweildauer_s": time.time() - zustand["seit"], "erwartet": zustand["erwartet"],
                                        "trefferquote": trefferquote, "gewichte": gewichte, "verlauf": list(verlauf)[-10:]})
    kg.setze_selbst("aufmerksamkeit_modell", {"uebergaenge": {a: dict(c) for a, c in uebergaenge.items()},
                                              "haeufigkeit": dict(haeufigkeit), "gewoehnung": gewoehnung})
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


def vorhersage(aktuell: str) -> str:
    """Nächster Fokus: Übergänge vom aktuellen Typ, mit der Grundrate geglättet (je weniger
    Beobachtungen, desto mehr Gewicht auf der Grundrate)."""
    folgen = uebergaenge.get(aktuell) or Counter()
    n = sum(folgen.values())
    gesamt = sum(haeufigkeit.values()) or 1
    w = n / (n + 5)
    kandidaten = set(folgen) | set(haeufigkeit) or {aktuell}
    return max(kandidaten, key=lambda t: w * (folgen[t] / n if n else 0) + (1 - w) * haeufigkeit[t] / gesamt)


def broadcast(ev):
    typ = str((ev.get("data") or {}).get("typ") or "?")
    if zustand["erwartet"] is not None:
        treffer.append(int(zustand["erwartet"] == typ))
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
        speichere()


if __name__ == "__main__":
    main()
