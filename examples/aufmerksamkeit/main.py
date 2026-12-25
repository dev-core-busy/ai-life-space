"""Aufmerksamkeit – Attention Schema Theory (Graziano; Indikator AST-1), ohne LLM.

* Modelliert den eigenen Aufmerksamkeitszustand: aktueller Fokus (Typ des verbreiteten Inhalts),
  Verweildauer, Verlauf, erwarteter nächster Fokus.
* Vorhersage durch konkurrierende Strategien (bleibt beim Fokus, gelernte Übergänge, kurzfristig
  bzw. langfristig häufigster Fokus); es gilt die mit der besten jüngsten Trefferquote.
* Vor den Mustern steht der Ablauf der eigenen Auswahl: Was wartet noch (mit den eigenen Gewichten nachgerechnet), und steht
  die nächste Zielrunde an, bevor der nächste Gedanke zu erwarten ist? Muster allein kamen live nie über die Grundrate (48 %
  gegen 51 %). Der Ablauf gilt je Grund nur, solange er dort mindestens so oft trifft wie die Muster. Vorhergesagt wird
  immer im Moment der Verbreitung – nie erst, wenn der nächste Kandidat schon da ist.
* Prüft die eigene Vorhersage bei jedem Broadcast (Trefferquote = Güte des Schemas, im selben
  Fenster wie der Verlauf, gegen den die Grundrate gemessen wird). Zustand übersteht Neustarts.
* Steuert die Aufmerksamkeit: Gewöhnung bei Festbeißen (gleicher Typ gewinnt zu oft), Rückkehr zu
  vernachlässigten Typen; veröffentlicht ``aufmerksamkeit.steuerung`` für den Arbeitsbereich.
* Der Zustand ist berichtbar (``selbst:aufmerksamkeit``) – Grundlage für Introspektion im Dialog.
"""

import threading
import time
from collections import Counter, defaultdict, deque
from statistics import median

import lifespace
from lifespace import kognition as kg

uebergaenge: dict[str, Counter] = defaultdict(Counter)
haeufigkeit: Counter = Counter()
FENSTER = 30
verlauf: deque = deque(maxlen=FENSTER)
gewichte: dict[str, float] = {}
gewoehnung: dict[str, float] = {}
# Welcher Inhaltstyp welches Bedürfnis bedient (wie im Arbeitsbereich)
BEDARF = {"verbund": "kontakt", "dialog": "kontakt", "sprache": "kontakt","ziel": "wachstum", "bild": "neugier", "lernen": "kompetenz",
          "gedanke": "neugier", "frage": "neugier", "erinnerung": "neugier", "metakognition": "gewissheit",
          "vorhersage": "gewissheit"}
treffer = deque(maxlen=FENSTER)
STRATEGIEN = ("bleiben", "uebergang", "kurz", "lang")
strategie_treffer: dict[str, deque] = {n: deque(maxlen=50) for n in STRATEGIEN}
strategie_vorhersage: dict[str, str | None] = {}
GRUENDE = ("warteschlange", "zielrunde", "kein_ziel")
ablauf_treffer: dict[str, deque] = {n: deque(maxlen=20) for n in GRUENDE}      # je Grund: [Ablauf traf, Muster traf]
dauern: dict[str, deque] = {}    # je Lage: Sekunden bis zur nächsten Verbreitung
DAUERN_LAGEN_MAX = 60
ZIEL_VERZUG_S = 15               # der Geist sieht zwischen zwei Durchgängen nach der Zielrunde (höchstens 30 s später)
zustand = {"fokus": None, "seit": time.time(), "erwartet": None, "muster": None, "grund": None, "ablauf": None, "lage": None, "ts": 0.0}
sperre = threading.RLock()       # broadcast (Zustell-Thread) und speichere (Haupt-Thread) teilen den Zustand


def objekt(v) -> dict:
    return v if isinstance(v, dict) else {}


def zahl(v) -> float | None:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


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
    for n, t in objekt(alt.get("ablauf_treffer")).items():
        if n in ablauf_treffer and isinstance(t, list):
            ablauf_treffer[n].extend([int(bool(x[0])), int(bool(x[1]))] for x in t if isinstance(x, list) and len(x) == 2)
    for lage, t in list(objekt(alt.get("dauern")).items())[-DAUERN_LAGEN_MAX:]:
        if isinstance(t, list) and (werte := [x for x in map(zahl, t) if x is not None]):
            dauern[lage] = deque(werte, maxlen=15)


def speichere():
    with sperre:
        _speichere()


def _speichere():
    trefferquote = round(sum(treffer) / len(treffer), 3) if treffer else None
    kg.setze_selbst("aufmerksamkeit", {"fokus": zustand["fokus"], "seit": zustand["seit"],
                                        "verweildauer_s": time.time() - zustand["seit"], "erwartet": zustand["erwartet"],
                                        "grund": zustand["grund"],
                                        "trefferquote": trefferquote, "gewichte": gewichte, "verlauf": list(verlauf),
                                        "strategien": {n: round(sum(t) / len(t), 3) if t else None
                                                       for n, t in strategie_treffer.items()},
                                        "ablauf": {n: {"proben": len(t), "treffer": sum(x[0] for x in t), "muster": sum(x[1] for x in t)}
                                                   for n, t in ablauf_treffer.items()}})
    kg.setze_selbst("aufmerksamkeit_modell", {"uebergaenge": {a: dict(c) for a, c in uebergaenge.items()},
                                              "haeufigkeit": dict(haeufigkeit), "gewoehnung": gewoehnung,
                                              "verlauf": list(verlauf), "treffer": list(treffer),
                                              "strategie_treffer": {n: list(t) for n, t in strategie_treffer.items()},
                                              "ablauf_treffer": {n: list(t) for n, t in ablauf_treffer.items()},
                                              "dauern": {n: list(t) for n, t in dauern.items()}})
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


def lage_von(d: dict) -> str:
    """Wovon abhängt, wie lange es bis zur nächsten Verbreitung dauert: Quelle, Stelle in der Gedankenkette, wartet noch etwas?"""
    quelle = f"strom:{d.get('kette')}" if d.get("quelle") == "strom" else str(d.get("typ") or "?")
    return f"{quelle}|{'voll' if d.get('wartend') else 'leer'}"


def aus_ablauf(d: dict, aktuell: str) -> tuple[str, str] | None:
    """Nächster Fokus aus dem, was über die Auswahl schon feststeht: (Fokus, Grund) oder None, wenn das nichts entscheidet."""
    gewohnt = dauern.get(lage_von(d))
    dauer = median(gewohnt) if gewohnt else None
    wartend = [w for w in (d.get("wartend") if isinstance(d.get("wartend"), list) else []) if isinstance(w, dict)]
    werte = []
    for w in wartend:
        sal, gewicht, alter, rest = zahl(w.get("salienz")), zahl(w.get("gewicht")), zahl(w.get("alter_s")) or 0.0, zahl(w.get("rest_s"))
        if sal is None or not w.get("typ") or (rest is not None and rest < (dauer or 0)):
            continue                                     # bis dahin verfallen
        typ = str(w["typ"])
        neu = sal / gewicht * gewichte.get(typ, gewicht) if gewicht else sal
        neu *= (1 + min(alter + (dauer or 0), 120) / 120) / (1 + min(alter, 120) / 120)       # Wartende steigen auf
        werte.append(((typ == "dialog", typ == "verbund", neu), typ))                          # Menschen, dann Partner, zuerst
    if werte:
        return max(werte)[1], "warteschlange"
    ziele, runde = zahl(d.get("ziele")), zahl(d.get("zielrunde_s"))
    if wartend or ziele is None or runde is None or dauer is None:
        return None
    if ziele > 0 and runde + ZIEL_VERZUG_S <= dauer:
        return "ziel", "zielrunde"
    andere = Counter({t: n for t, n in uebergaenge.get(aktuell, Counter()).items() if t != "ziel"})
    return (andere.most_common(1)[0][0], "kein_ziel") if andere else None


def vorhersage(aktuell: str) -> str:
    """Nächster Fokus: Vorschlag der Strategie mit der besten jüngsten Trefferquote
    (bei Gleichstand in der Reihenfolge von STRATEGIEN; ohne Erfahrung zählt 0,5)."""
    strategie_vorhersage.clear()
    strategie_vorhersage.update(strategien(aktuell))
    beste = max(STRATEGIEN, key=lambda n: (sum(strategie_treffer[n]) / len(strategie_treffer[n])
                                           if strategie_treffer[n] else 0.5, -STRATEGIEN.index(n)))
    return strategie_vorhersage[beste]


def erwarte(d: dict, typ: str):
    """Vorhersage festlegen: Muster, außer der Ablauf entscheidet und hat sich aus diesem Grund bewährt."""
    muster = vorhersage(typ)
    ablauf = aus_ablauf(d, typ)
    if ablauf and ablauf[1] == "kein_ziel" and muster != "ziel":
        ablauf = None                                    # die Muster erwarten ohnehin kein Ziel
    bewaehrt = ablauf and sum(x[0] for x in ablauf_treffer[ablauf[1]]) >= sum(x[1] for x in ablauf_treffer[ablauf[1]])
    zustand.update({"muster": muster, "ablauf": ablauf, "erwartet": ablauf[0] if bewaehrt else muster,
                    "grund": ablauf[1] if bewaehrt else "muster"})


def dauer_merken(typ: str, ts: float):
    lage, seit = zustand["lage"], ts - zustand["ts"]
    if not lage or not 0 < seit < 3600:
        return
    if typ == "ziel" and lage.endswith("|leer"):         # Die Zielrunde kam dazwischen: Es hätte noch länger gedauert, wie lange, ist unbekannt
        if not (lage in dauern and seit > median(dauern[lage])):
            return
        seit += ZIEL_VERZUG_S
    # Kam sie erst nach mehr als der gewohnten Zeit, dauert es jetzt MINDESTENS so lange. Ohne das lernte das Modell eine längere Denkpause
    # nie: Live waren es 540 statt 150 s, jedes Mal kam die Zielrunde dazwischen, und das Ziel wurde nie erwartet.
    if lage not in dauern and len(dauern) >= DAUERN_LAGEN_MAX:
        dauern.pop(next(iter(dauern)))
    dauern.setdefault(lage, deque(maxlen=15)).append(round(seit, 1))


def broadcast(ev):
    with sperre:
        _broadcast(ev)


def _broadcast(ev):
    d = objekt(ev.get("data"))
    typ, ts = str(d.get("typ") or "?"), zahl(ev.get("ts")) or time.time()
    if zustand["erwartet"] is not None:
        treffer.append(int(zustand["erwartet"] == typ))
    for n, vorschlag in strategie_vorhersage.items():
        strategie_treffer[n].append(int(vorschlag == typ))
    if zustand["ablauf"]:
        ablauf_treffer[zustand["ablauf"][1]].append([int(zustand["ablauf"][0] == typ), int(zustand["muster"] == typ)])
    dauer_merken(typ, ts)
    if zustand["fokus"] is not None:
        uebergaenge[zustand["fokus"]][typ] += 1
    if typ != zustand["fokus"]:
        zustand.update({"fokus": typ, "seit": time.time()})
    verlauf.append(typ)
    haeufigkeit[typ] += 1
    steuere(typ)                                         # zuerst: Die neuen Gewichte entscheiden über das Wartende mit
    zustand.update({"lage": lage_von(d), "ts": ts})
    erwarte(d, typ)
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
