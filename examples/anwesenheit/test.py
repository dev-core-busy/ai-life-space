"""Prüfstand der Gesichtszuordnung (für Selbständerungen gesperrt).

Simulierte Gesichtsmerkmale (128 Werte, wie SFace): sechs Menschen, darunter ein Doppelgänger-Paar,
unterschiedlich gute Aufnahmen, wechselnde Besetzung vor der Kamera. Bewertet wird, ob dieselbe Person
immer dieselbe Kennung bekommt (keine Verwechslung, kein doppeltes Anlegen, keine Zusammenlegung).
Messwert 0 … 1, höher ist besser. Feste Zufallszahlen – jeder Lauf ist gleich.
"""

import json
import math
import random
from collections import Counter, defaultdict

import main

D = 128


def einheit(v):
    n = math.sqrt(sum(x * x for x in v)) or 1.0
    return [x / n for x in v]


def zufall(rng):
    return einheit([rng.gauss(0, 1) for _ in range(D)])


def probe(rng, basis, streuung):
    return einheit([b + rng.gauss(0, streuung / math.sqrt(D)) for b in basis])


def menschen(rng):
    basen = [zufall(rng) for _ in range(5)]
    # Doppelgänger von Mensch 0 (Grundähnlichkeit ~0,5)
    basen.append(einheit([0.5 * a + 0.87 * b for a, b in zip(basen[0], zufall(rng))]))
    return basen


def lauf(seed: int) -> dict:
    rng = random.Random(seed)
    basen = menschen(rng)
    zu = main.Zuordnung()
    jetzt = 1_000_000.0
    zuordnung = defaultdict(Counter)       # Kennung → wahre Person → Anzahl
    gesamt = 0
    anwesend = {0}
    for _ in range(600):
        jetzt += 1.0
        if rng.random() < 0.03:            # jemand kommt oder geht
            anwesend ^= {rng.randrange(len(basen))}
        gesichter, wahr = [], []
        for m in sorted(anwesend):
            if rng.random() < 0.25:        # weggedreht, verdeckt
                continue
            qual = rng.random()
            streuung = 0.6 + 0.6 * qual + (0.9 if rng.random() < 0.05 else 0)
            gesichter.append({"merkmale": probe(rng, basen[m], streuung), "groesse": int(40 + 120 * (1 - qual)),
                              "schaerfe": 20 + 200 * rng.random(), "konfidenz": 0.9})
            wahr.append(m)
        erkannt, _ = zu.zuordnen(gesichter, jetzt)
        # Zuordnung der Kennungen zu den wahren Personen über die Reihenfolge der brauchbaren Gesichter nachvollziehen
        for g, m in zip(gesichter, wahr):
            if not zu.brauchbar(g):
                continue
            gesamt += 1
            best = max(((pid, max(main.aehnlichkeit(g["merkmale"], p) for p in zu.personen[pid]["merkmale"]))
                        for pid in erkannt), key=lambda x: x[1], default=(None, 0))
            if best[0] is not None and best[1] >= main.SCHWELLE:
                zuordnung[best[0]][m] += 1
    richtig = falsch = 0
    kennungen_je_person = defaultdict(set)
    for pid, zaehler in zuordnung.items():
        mehrheit, n = zaehler.most_common(1)[0]
        richtig += n
        falsch += sum(zaehler.values()) - n
        kennungen_je_person[mehrheit].add(pid)
    doppelt = sum(len(k) - 1 for k in kennungen_je_person.values())
    zusammengelegt = sum(1 for z in zuordnung.values() if len(z) > 1 and sorted(z.values())[-2] >= 5)
    nicht_erkannt = gesamt - richtig - falsch
    wert = (richtig - 3 * falsch - 0.2 * nicht_erkannt) / max(1, gesamt) - 0.05 * doppelt - 0.1 * zusammengelegt
    return {"richtig": richtig, "falsch": falsch, "nicht_erkannt": nicht_erkannt, "doppelt": doppelt,
            "zusammengelegt": zusammengelegt, "wert": max(0.0, min(1.0, wert))}


ergebnisse = [lauf(s) for s in (1, 2, 3)]
print(json.dumps(ergebnisse, ensure_ascii=False))
print(json.dumps({"messwert": round(sum(e["wert"] for e in ergebnisse) / len(ergebnisse), 4)}))
