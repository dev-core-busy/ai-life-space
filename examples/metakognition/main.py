"""Metakognition – Higher-Order-Theorien (Rosenthal, Lau; Indikatoren HOT-2, HOT-3).

* Realitätsüberwachung: Jeder verbreitete Inhalt wird als Wahrnehmung, Vorstellung, Erinnerung oder
  Schlussfolgerung markiert (aus seiner Herkunft – nicht geraten).
* Gewissheit: Nach jeder eigenen Antwort schätzt das System seine Sicherheit. Das Ergebnis wird
  später gegen die Wirklichkeit geprüft (Rückmeldung im nächsten Beitrag derselben Person,
  Zielerfolg) → Kalibrierung als Brier-Score.
* Selbstprüfung mit Ground Truth: alle 30 Minuten eine Aufgabe aus der eingefrorenen Bewertung
  (lifespace.bewertung) lösen, Gewissheit schätzen, deterministisch prüfen → Kalibrierung, auch
  wenn gerade niemand mit dem System spricht.
* Hohe Gewissheit + Fehler → Meldung in den Arbeitsbereich und Anstoß zur Reflexion.
"""

import queue
import random
import time

from lifespace import bewertung

import lifespace
from lifespace import kognition as kg

HERKUNFT = {"dialog.eingabe": "wahrnehmung", "mikrofon.transkript": "wahrnehmung", "mikrofon.weckwort": "wahrnehmung",
            "wahrnehmung.bild": "wahrnehmung", "strom": "vorstellung", "vorhersage": "schlussfolgerung",
            "metakognition": "schlussfolgerung", "ziel.neu": "absicht"}
eingang: queue.Queue = queue.Queue()
offen: dict[str, dict] = {}            # Person -> letzte bewertete Antwort


def zustand(**neu):
    z = kg.selbst("metakognition", {}) or {}
    z.update(neu)
    kg.setze_selbst("metakognition", z)


def brier(p: float, ok: bool):
    m = kg.metrik("metakognition")
    m["summe"] = m.get("summe", 0.0) + (p - (1.0 if ok else 0.0)) ** 2
    m["anzahl"] = m.get("anzahl", 0) + 1
    m["brier"] = round(m["summe"] / m["anzahl"], 4)
    lifespace.memory.set("metrik:metakognition", m, geteilt=True)
    zustand(brier=m["brier"], pruefungen=m["anzahl"])
    if p >= 0.8 and not ok:
        lifespace.events.publish("ws.kandidat", {"typ": "metakognition", "salienz": 0.7, "realitaet": "schlussfolgerung",
                                                 "inhalt": "Ich war mir sehr sicher und lag trotzdem falsch – "
                                                           "meine Selbsteinschätzung muss vorsichtiger werden."})
        lifespace.events.publish("reflexion.anstoss", {"grund": "fehlkalibrierung"})


def antwort_bewerten(d: dict):
    urteil = kg.frage_json(
        f"Frage von {d.get('an')}: {d.get('auf')}\nMeine Antwort: {d.get('text')}\n\n"
        "Wie sicher bin ich, dass diese Antwort zutrifft und dem Gegenüber wirklich hilft? "
        '{"gewissheit": 0.0-1.0, "grund": "…"}', {})
    try:
        p = max(0.0, min(1.0, float((urteil or {}).get("gewissheit"))))
    except (TypeError, ValueError):
        return
    offen[str(d.get("an"))] = {"p": p, "antwort": str(d.get("text"))[:800], "zeit": time.time()}
    zustand(gewissheit=p, grund=str((urteil or {}).get("grund", ""))[:300])


def rueckmeldung(d: dict):
    person = str(d.get("von") or "mensch")
    vorher = offen.pop(person, None)
    if not vorher or time.time() - vorher["zeit"] > 3600:
        return
    urteil = kg.frage_json(
        f"Meine Antwort: {vorher['antwort']}\nDarauf schreibt {person}: {d.get('text')}\n\n"
        "Zeigt diese Reaktion, dass meine Antwort falsch, unpassend oder missverstanden war? "
        '{"fehler": true|false, "eindeutig": true|false}', {})
    if isinstance(urteil, dict) and urteil.get("eindeutig"):
        brier(vorher["p"], not bool(urteil.get("fehler")))


SELBSTPRUEFUNG_S = 1800


def selbstpruefung():
    energie = float(((kg.selbst("antrieb", {}) or {}).get("bedarf") or {}).get("energie", 0))
    if energie >= 0.8:
        return
    kategorie, frage, pruefe = random.choice(bewertung.AUFGABEN)
    antwort = kg.antwort([{"role": "system", "content": kg.KERN}, {"role": "user", "content": frage}])
    urteil = kg.frage_json(
        f"Aufgabe: {frage}\nMeine Antwort: {antwort}\n\nWie sicher bin ich, dass meine Antwort die Aufgabe "
        'exakt erfüllt (Inhalt UND Formvorgaben)? {"gewissheit": 0.0-1.0}', {})
    try:
        p = max(0.0, min(1.0, float((urteil or {}).get("gewissheit"))))
    except (TypeError, ValueError):
        return
    ok = bool(pruefe(antwort.strip()))
    zustand(gewissheit=p, grund=f"Selbstprüfung {kategorie}: {'richtig' if ok else 'falsch'}")
    brier(p, ok)
    kg.zaehle("metakognition", "selbstpruefung_richtig" if ok else "selbstpruefung_falsch")


def verarbeite(ev: dict):
    t, d = ev["topic"], ev.get("data") or {}
    if t == "ws.broadcast":
        zustand(realitaet=HERKUNFT.get(d.get("quelle"), HERKUNFT.get(d.get("typ"), "erinnerung")),
                inhalt=str(d.get("inhalt"))[:200], zeit=time.time())
    elif t == "dialog.antwort":
        antwort_bewerten(d)
    elif t == "dialog.eingabe":
        rueckmeldung(d)
    elif t == "ziel.erledigt" and d.get("gewissheit") is not None:
        try:
            brier(max(0.0, min(1.0, float(d["gewissheit"]))), bool(d.get("erreicht")))
        except (TypeError, ValueError):
            pass


def main():
    for muster in ("ws.broadcast", "dialog.antwort", "dialog.eingabe", "ziel.erledigt"):
        lifespace.events.subscribe(muster, eingang.put)
    print("Metakognition läuft.", flush=True)
    naechste = time.time() + 120
    while True:
        try:
            ev = eingang.get(timeout=max(1, naechste - time.time()))
        except queue.Empty:
            ev = None
        try:
            if ev is not None:
                verarbeite(ev)
            if time.time() >= naechste:
                selbstpruefung()
                naechste = time.time() + SELBSTPRUEFUNG_S
        except lifespace.LifespaceError as exc:
            print(f"Fehler: {exc}", flush=True)


if __name__ == "__main__":
    main()
