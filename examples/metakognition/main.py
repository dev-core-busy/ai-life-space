"""Metakognition – Higher-Order-Theorien (Rosenthal, Lau; Indikatoren HOT-2, HOT-3).

* Realitätsüberwachung: Jeder verbreitete Inhalt wird als Wahrnehmung, Vorstellung, Erinnerung oder
  Schlussfolgerung markiert (aus seiner Herkunft – nicht geraten).
* Gewissheit: Nach jeder eigenen Antwort schätzt das System seine Sicherheit. Das Ergebnis wird
  später gegen die Wirklichkeit geprüft (Rückmeldung im nächsten Beitrag derselben Person,
  Zielerfolg) → Kalibrierung als Brier-Score.
* Selbstprüfung mit Ground Truth: alle 30 Minuten eine Aufgabe aus der eingefrorenen Bewertung
  (lifespace.bewertung) lösen, Gewissheit schätzen, deterministisch prüfen → Kalibrierung, auch
  wenn gerade niemand mit dem System spricht.
* Kalibrierung lernen (lifespace.kalibrierung): aus der eigenen Bilanz je Quelle und
  Gewissheitsstufe wird die rohe Selbsteinschätzung des LLM korrigiert; gemessen wird über die
  letzten 100 Proben.
* Hohe Gewissheit + Fehler → Meldung in den Arbeitsbereich und Anstoß zur Reflexion.
"""

import queue
import random
import time

from lifespace import bewertung, kalibrierung

import lifespace
from lifespace import kognition as kg

HERKUNFT = {"dialog.eingabe": "wahrnehmung", "mikrofon.transkript": "wahrnehmung", "mikrofon.weckwort": "wahrnehmung",
            "wahrnehmung.bild": "wahrnehmung", "strom": "vorstellung", "vorhersage": "schlussfolgerung",
            "metakognition": "schlussfolgerung", "ziel.neu": "absicht"}
eingang: queue.Queue = queue.Queue()
offen: dict[str, dict] = {}            # Gesprächspartner -> letzte Antwort, deren Wirkung noch offen ist
MENSCH = "mensch"                      # wer spricht, heißt mal „mensch“, mal „stimme“, mal beim Namen – es ist dasselbe Gespräch


def zustand(**neu):
    z = kg.selbst("metakognition", {}) or {}
    z.update(neu)
    kg.setze_selbst("metakognition", z)


def brier(p_roh: float, ok: bool, quelle: str, p_kal: float | None = None):
    m = kalibrierung.verbuche(p_roh, ok, quelle, p_kal)
    p = m["proben"][-1]["k"]
    zustand(brier=m["brier"], brier_roh=m["brier_roh"], pruefungen=m["anzahl"])
    if p >= 0.8 and not ok:
        lifespace.events.publish("ws.kandidat", {"typ": "metakognition", "salienz": 0.7, "realitaet": "schlussfolgerung",
                                                 "inhalt": "Ich war mir sehr sicher und lag trotzdem falsch – "
                                                           "meine Selbsteinschätzung muss vorsichtiger werden."})
        lifespace.events.publish("reflexion.anstoss", {"grund": "fehlkalibrierung"})


def quelle_fuer(person) -> str:
    """Nur Gespräche mit Menschen zählen als „dialog“ (daran misst der Controller Bezug und Perspektive) –
    Übungen mit dem KI-Erzieher und Fragen des Prüfstands laufen unter eigener Quelle (0.11.40)."""
    return f"dialog:{person}" if person in kg.INTERNE_PARTNER else "dialog"


def partner(d: dict, feld: str) -> str:
    wer = str(d.get(feld) or "")
    return wer if wer in kg.INTERNE_PARTNER else MENSCH


def antwort_bewerten(d: dict):
    if not d.get("auf") or d.get("rueckmeldung") or d.get("stoerung"):
        return                                   # Meldungen und „kann gerade nicht denken“ sind keine Antworten
    urteil = kg.frage_json(
        f"Frage von {d.get('an')}: {d.get('auf')}\nMeine Antwort: {d.get('text')}\n\n"
        "Wie sicher bin ich, dass diese Antwort zutrifft und dem Gegenüber wirklich hilft? "
        '{"gewissheit": 0.0-1.0, "grund": "…"}', {})
    try:
        p = max(0.0, min(1.0, float((urteil or {}).get("gewissheit"))))
    except (TypeError, ValueError):
        return
    an = partner(d, "an")
    quelle = quelle_fuer(an)
    pk = kalibrierung.kalibriert(p, quelle)
    offen[an] = {"p": p, "pk": pk, "frage": str(d.get("auf"))[:500], "antwort": str(d.get("text"))[:800], "zeit": time.time(), "q": quelle}
    zustand(gewissheit=pk, gewissheit_roh=p, grund=str((urteil or {}).get("grund", ""))[:300])


def rueckmeldung(d: dict):
    if d.get("freigabe_antwort") or d.get("leinwand") or not str(d.get("text") or "").strip():
        return                                   # ein Klick auf der Leinwand ist keine Reaktion auf meine Antwort
    person = partner(d, "von")
    vorher = offen.pop(person, None)
    if not vorher or time.time() - vorher["zeit"] > 3600:
        return
    ok = reaktion_deuten(vorher.get("frage", ""), vorher["antwort"], str(d.get("text")))
    if ok is not None:
        brier(vorher["p"], ok, vorher.get("q") or quelle_fuer(person), vorher.get("pk"))


def reaktion_deuten(frage: str, antwort: str, reaktion: str) -> bool | None:
    """Hat meine Antwort gepasst? Nur aus der Reaktion abgelesen, nicht aus meiner Meinung über sie; None = nicht zu erkennen."""
    urteil = kg.frage_json(
        f"Der Mensch sagte: {frage}\nIch antwortete: {antwort}\nDarauf sagt er: {reaktion}\n\n"
        "Was zeigt seine Reaktion über MEINE ANTWORT?\n"
        "- \"daneben\": Er widerspricht, beschwert sich, schimpft, berichtigt mich, wiederholt seine Bitte oder muss sie mir noch einmal erklären.\n"
        "- \"passt\": Er stimmt zu, bedankt sich, beantwortet meine Frage oder führt genau dieses Gespräch weiter, als sei er verstanden worden.\n"
        "- \"unklar\": Er wechselt das Thema, beschwert sich über etwas anderes als diese Antwort, oder es ist nicht zu erkennen. Im Zweifel dieses.\n"
        '{"urteil": "daneben"|"passt"|"unklar"}', {})
    return {"daneben": False, "passt": True}.get(str(urteil.get("urteil")) if isinstance(urteil, dict) else "")


def gesprochen(ev: dict) -> dict | None:
    """Gesprochene Nachricht an mich – nur vom Controller, nicht aus Radio oder Fernsehen. (Bis 0.11.63 zählten nur getippte Reaktionen.)"""
    d = ev.get("data") if isinstance(ev.get("data"), dict) else {}
    if ev.get("von") != "controller" or d.get("nur_stopp") or not (d.get("angesprochen") is True or not d.get("weckwort_noetig")):
        return None
    return {"von": MENSCH, "text": d.get("text")}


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
    pk = kalibrierung.kalibriert(p, f"selbstpruefung:{kategorie}")
    ok = bool(pruefe(antwort.strip()))
    zustand(gewissheit=pk, gewissheit_roh=p, grund=f"Selbstprüfung {kategorie}: {'richtig' if ok else 'falsch'}")
    brier(p, ok, f"selbstpruefung:{kategorie}", pk)
    kg.zaehle("metakognition", "selbstpruefung_richtig" if ok else "selbstpruefung_falsch")
    verlauf_merken(ok, kategorie)


VERLAUF_MAX = 400


def verlauf_merken(ok: bool, kategorie: str):
    """Ergebnisse der eingefrorenen Aufgaben über die Zeit – daran misst der Prüfstand, ob ich dazulerne."""
    v = lifespace.memory.get("metrik:selbstpruefung_verlauf", [], geteilt=True)
    v = [x for x in v if isinstance(x, dict)] if isinstance(v, list) else []
    v.append({"zeit": time.time(), "ok": ok, "kategorie": kategorie, "version": bewertung.BEWERTUNG_VERSION})
    lifespace.memory.set("metrik:selbstpruefung_verlauf", v[-VERLAUF_MAX:], geteilt=True)


def verarbeite(ev: dict):
    t, d = ev["topic"], ev.get("data") or {}
    if t == "ws.broadcast":
        zustand(realitaet=HERKUNFT.get(d.get("quelle"), HERKUNFT.get(d.get("typ"), "erinnerung")),
                inhalt=str(d.get("inhalt"))[:200], zeit=time.time())
    elif t == "dialog.antwort":
        if not d.get("ansage"):                  # von selbst Gesagtes antwortet auf keine Frage
            with lifespace.llm.vorrang():        # sonst fällt die Messung aus, sobald der Hintergrund sein Kontingent verbraucht hat
                antwort_bewerten(d)
    elif t in ("dialog.eingabe", "mikrofon.transkript"):
        d = d if t == "dialog.eingabe" else gesprochen(ev)
        if d:
            with lifespace.llm.vorrang():
                rueckmeldung(d)
    elif t == "ziel.erledigt" and d.get("gewissheit") is not None:
        try:
            brier(max(0.0, min(1.0, float(d["gewissheit"]))), bool(d.get("erreicht")), "ziel")
        except (TypeError, ValueError):
            pass


def main():
    for muster in ("ws.broadcast", "dialog.antwort", "dialog.eingabe", "mikrofon.transkript", "ziel.erledigt"):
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
                naechste = time.time() + SELBSTPRUEFUNG_S   # vorher setzen: ein Fehler darf kein Dauerfeuer auslösen
                selbstpruefung()
        except lifespace.LifespaceError as exc:
            print(f"Fehler: {exc}", flush=True)
        except Exception as exc:  # noqa: BLE001 – ein kaputtes Ereignis darf die Metakognition nicht beenden
            print(f"Fehler ({type(exc).__name__}): {exc}", flush=True)


if __name__ == "__main__":
    main()
