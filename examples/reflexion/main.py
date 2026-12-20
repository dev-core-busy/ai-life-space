"""Reflexion – Lernen ohne Gewichtsänderung (Generative Agents, Reflexion, ExpeL, ACE).

1. Unbewertete Episoden: Wichtigkeit (1–10) und Stichwörter vom LLM (A-MEM-Notiz).
2. Übersteigt die Summe der Wichtigkeit seit der letzten Reflexion eine Schwelle (oder kommt ein
   Anstoß nach einem gescheiterten Ziel): Leitfragen → Belege abrufen → Einsichten als Deltas
   (ADD/UPVOTE/DOWNVOTE/EDIT, nie Komplett-Neufassung).
3. Nachts: Konsolidieren und Vergessen (alte, unwichtige, nie abgerufene Episoden).
"""

import json
import time

import lifespace
from lifespace import kognition as kg

SCHWELLE = 40


def bewerte_neue():
    offen = [e for e in kg.letzte_episoden(60) if e.get("wichtigkeit") is None][:20]
    if not offen:
        return 0
    liste = "\n".join(f"{i}. {e['text'][:300]}" for i, e in enumerate(offen))
    antwort = kg.frage_json(
        "Bewerte jede Erinnerung: Wichtigkeit 1 (belanglos) bis 10 (prägend) und 3–6 Stichwörter.\n\n"
        f"{liste}\n\n" + 'Format: [{"nr": 0, "wichtigkeit": 5, "stichwoerter": ["…"]}, …]', [])
    summe = 0
    for item in antwort if isinstance(antwort, list) else []:
        try:
            e = offen[int(item["nr"])]
        except (KeyError, ValueError, IndexError, TypeError):
            continue
        try:
            w = max(1, min(10, int(item.get("wichtigkeit", 5))))
        except (TypeError, ValueError):
            w = 5
        wert = {k: v for k, v in e.items() if k != "key"}
        wert["wichtigkeit"] = w
        if isinstance(item.get("stichwoerter"), list):
            wert["stichwoerter"] = [str(s).lower()[:40] for s in item["stichwoerter"]][:8]
        lifespace.memory.set(e["key"], wert, geteilt=True)
        summe += w
    return summe


def reflektiere(anlass: str):
    seit = kg.selbst("letzte_reflexion", 0) or 0
    neu = [e for e in kg.letzte_episoden(40, seit)]
    if not neu:
        return
    fragen = kg.frage_json(
        "Hier sind meine jüngsten Erfahrungen:\n" + "\n".join(f"- {e['text'][:250]}" for e in neu[-25:]) +
        f"\n\nAnlass: {anlass}\nWelche 3 Fragen über mich, meine Ziele oder die Menschen um mich sollte ich "
        'mir jetzt stellen, um daraus zu lernen? Format: ["…", "…", "…"]', [])
    if not isinstance(fragen, list):
        return
    belege = []
    for f in fragen[:3]:
        for e in kg.erinnere(str(f), 4, verbund=False):      # Einsichten entstehen aus Eigenem
            belege.append(f"[{e['key']}] {e['text'][:250]}")
    vorhandene = kg.einsichten(15)
    ops = kg.frage_json(
        "Leitfragen: " + json.dumps(fragen, ensure_ascii=False) + "\n\nBelege:\n" + "\n".join(belege[:15]) +
        "\n\nBisherige Einsichten:\n" + "\n".join(f"{e['key']}: {e['text']} (Stimmen {e.get('stimmen', 1)})"
                                                  for e in vorhandene) +
        "\n\nLeite allgemeine, handlungsleitende Einsichten ab. Verändere die Liste nur mit einzelnen "
        "Operationen: ADD (neue Einsicht mit Belegen), UPVOTE/DOWNVOTE (bestätigt/widerlegt), EDIT (präzisieren). "
        'Höchstens 4 Operationen. Format: [{"op": "ADD", "text": "…", "belege": ["ep:…"]}, '
        '{"op": "UPVOTE", "key": "einsicht:…"}]', [])
    angewendet = [kg.einsicht_operation(o) for o in ops if isinstance(o, dict)] if isinstance(ops, list) else []
    kg.setze_selbst("letzte_reflexion", kg.jetzt())
    kg.merke(f"Reflexion ({anlass}): {len([a for a in angewendet if a])} Änderungen an meinen Einsichten",
             typ="reflexion", quelle="reflexion", wichtigkeit=4)
    lifespace.events.publish("reflexion.fertig", {"anlass": anlass, "aenderungen": len([a for a in angewendet if a])})


def lerne_aus_misserfolg(key: str):
    z = lifespace.memory.get(key, None, geteilt=True)
    if not isinstance(z, dict):
        return
    op = kg.frage_json(
        f"Mein Ziel '{z.get('text')}' ist gescheitert. Verlauf/Ergebnis:\n{str(z.get('ergebnis'))[:1500]}\n\n"
        "Was ist die wichtigste Lehre für künftige ähnliche Ziele? Eine konkrete, allgemeine Regel. "
        '{"text": "…"}', {})
    if isinstance(op, dict) and op.get("text"):
        kg.einsicht_operation({"op": "ADD", "text": op["text"], "belege": [key]})


def konsolidiere():
    """Vergessen: Episoden älter als 30 Tage, Wichtigkeit ≤ 3, nie abgerufen – und abgewählte Einsichten.
    Nie löschen, nur archivieren (Präfix ``archiv:``)."""
    grenze = kg.jetzt() - 30 * 86400
    weg = 0
    for k in lifespace.memory.keys("ep:", geteilt=True):
        e = lifespace.memory.get(k, None, geteilt=True)
        if isinstance(e, dict) and e.get("erstellt", 0) < grenze and (e.get("wichtigkeit") or 5) <= 3 \
                and not e.get("zugriffe"):
            kg.archiviere(k)
            weg += 1
    for k in lifespace.memory.keys("einsicht:", geteilt=True):   # kg.einsichten() filtert stimmen <= 0 schon aus
        e = lifespace.memory.get(k, None, geteilt=True)
        if isinstance(e, dict) and (e.get("stimmen", 1) or 0) <= 0:
            kg.archiviere(k)
    return weg


ANSTOSS_ABSTAND_S = 1800


def main():
    anlass = lifespace.events.trigger()
    if anlass:
        letzter = kg.selbst("letzter_anstoss", 0) or 0
        if kg.jetzt() - letzter < ANSTOSS_ABSTAND_S:
            return                          # höchstens alle 30 Minuten (Schutz vor Rückkopplung)
        kg.setze_selbst("letzter_anstoss", kg.jetzt())
    if anlass and (anlass.get("data") or {}).get("key"):
        lerne_aus_misserfolg(anlass["data"]["key"])
    summe = bewerte_neue()
    stand = (kg.selbst("wichtigkeit_seit_reflexion", 0) or 0) + summe
    nachts = time.localtime().tm_hour == 3
    if stand >= SCHWELLE or anlass or nachts:
        reflektiere("Anstoß" if anlass else ("Nacht" if nachts else "Schwelle"))
        stand = 0
    kg.setze_selbst("wichtigkeit_seit_reflexion", stand)
    archiviert = kg.einsichten_begrenzen()
    if archiviert:
        print(f"{archiviert} schwache Einsichten archiviert", flush=True)
    if nachts:
        print(f"Konsolidiert, vergessen: {konsolidiere()}", flush=True)


if __name__ == "__main__":
    main()
