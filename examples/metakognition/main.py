"""Metakognition – Higher-Order-Theorien (Rosenthal, Lau; Indikatoren HOT-2, HOT-3).

* Realitätsüberwachung: Jeder verbreitete Inhalt wird als Wahrnehmung, Vorstellung, Erinnerung oder
  Schlussfolgerung markiert (aus seiner Herkunft – nicht geraten).
* Gewissheit: Nach jeder eigenen Antwort schätzt das System seine Sicherheit. Das Ergebnis wird
  später gegen die Wirklichkeit geprüft (Rückmeldung im nächsten Beitrag derselben Person,
  Zielerfolg) → Kalibrierung als Brier-Score.
* Hohe Gewissheit + Fehler → Meldung in den Arbeitsbereich und Anstoß zur Reflexion.
"""

import queue
import time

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
        '{"gewissheit": 0.0-1.0, "grund": "…"}', {}, max_tokens=800)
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
        '{"fehler": true|false, "eindeutig": true|false}', {}, max_tokens=600)
    if isinstance(urteil, dict) and urteil.get("eindeutig"):
        brier(vorher["p"], not bool(urteil.get("fehler")))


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
    while True:
        ev = eingang.get()
        try:
            verarbeite(ev)
        except lifespace.LifespaceError as exc:
            print(f"Fehler: {exc}", flush=True)


if __name__ == "__main__":
    main()
