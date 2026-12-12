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
verlauf: deque = deque(maxlen=30)
gewichte: dict[str, float] = {}
treffer = deque(maxlen=100)
zustand = {"fokus": None, "seit": time.time(), "erwartet": None}


def lade():
    alt = kg.selbst("aufmerksamkeit_modell", {}) or {}
    for a, folgen in (alt.get("uebergaenge") or {}).items():
        uebergaenge[a].update(folgen)
    gewichte.update(alt.get("gewichte") or {})


def speichere():
    trefferquote = round(sum(treffer) / len(treffer), 3) if treffer else None
    kg.setze_selbst("aufmerksamkeit", {"fokus": zustand["fokus"], "seit": zustand["seit"],
                                        "verweildauer_s": time.time() - zustand["seit"], "erwartet": zustand["erwartet"],
                                        "trefferquote": trefferquote, "gewichte": gewichte, "verlauf": list(verlauf)[-10:]})
    kg.setze_selbst("aufmerksamkeit_modell", {"uebergaenge": {a: dict(c) for a, c in uebergaenge.items()},
                                              "gewichte": gewichte})
    if trefferquote is not None:
        m = kg.metrik("aufmerksamkeit")
        m.update({"trefferquote": trefferquote, "vorhersagen": len(treffer)})
        lifespace.memory.set("metrik:aufmerksamkeit", m, geteilt=True)


def steuere(typ: str):
    """Gewöhnung an den Dauerfokus, Erholung aller anderen Gewichte Richtung 1."""
    for t in list(gewichte):
        gewichte[t] = round(gewichte[t] + (1.0 - gewichte[t]) * 0.15, 3)
    letzte = list(verlauf)[-5:]
    if len(letzte) == 5 and all(t == typ for t in letzte):
        gewichte[typ] = round(max(0.3, gewichte.get(typ, 1.0) * 0.6), 3)
    lifespace.events.publish("aufmerksamkeit.steuerung", {"gewichte": gewichte})


def broadcast(ev):
    typ = str((ev.get("data") or {}).get("typ") or "?")
    if zustand["erwartet"] is not None:
        treffer.append(int(zustand["erwartet"] == typ))
    if zustand["fokus"] is not None:
        uebergaenge[zustand["fokus"]][typ] += 1
    if typ != zustand["fokus"]:
        zustand.update({"fokus": typ, "seit": time.time()})
    verlauf.append(typ)
    folgen = uebergaenge.get(typ)
    zustand["erwartet"] = folgen.most_common(1)[0][0] if folgen else typ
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
