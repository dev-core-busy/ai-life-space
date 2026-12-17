"""Vorhersage – Predictive Processing (Friston/Seth; PP-1) und Kontingenzen (Embodiment, AE-2). Ohne LLM.

* Weltmodell: erwartete Rate je Ereignisart, getrennt nach Tageszeit (gleitende Mittelwerte).
  Jedes Ereignis bekommt eine Überraschung (−log p); große Überraschung erhöht im Arbeitsbereich die
  Salienz (``vorhersage.ueberraschung``) und wird als Kandidat gemeldet.
* Kontingenzen: Nach eigenen Handlungen (Antwort, Ziel, Fähigkeit, Lautsprecher) wird gezählt, welche
  Ereignisse innerhalb von 2 Minuten folgen – das System lernt, was seine Handlungen bewirken, und
  sagt die Folge vorher (Trefferquote).
"""

import math
import queue
import time
from collections import deque

import lifespace
from lifespace import kognition as kg

BEOBACHTET = ["dialog.*", "mikrofon.*", "kamera.*", "wahrnehmung.*", "ziel.*", "faehigkeit.*", "skript.*",
              "selbstoptimierung.*", "freigabe.*"]
HANDLUNGEN = {"dialog.antwort", "ziel.neu", "faehigkeit.ausfuehren", "faehigkeit.lernen"}
FOLGE_S = 120
FENSTER_GROESSE = 50       # Überraschungen je Messfenster (für den Lerntrend des Prüfstands)
FENSTER_MAX = 24
eingang: queue.Queue = queue.Queue()
modell = {"raten": {}, "kontingenzen": {}, "treffer": [], "ueberraschungen": [], "fenster": [], "im_fenster": []}
offen: deque = deque(maxlen=50)          # (Handlung, Zeit, Vorhersage)


def lade():
    modell.update(kg.selbst("vorhersage_modell", {}) or {})


def speichere():
    u = modell["ueberraschungen"][-200:]
    alt, neu = u[:len(u) // 2], u[len(u) // 2:]
    mittel = lambda xs: round(sum(xs) / len(xs), 3) if xs else None  # noqa: E731
    trend = round(mittel(neu) - mittel(alt), 3) if alt and neu else None
    tr = modell["treffer"][-100:]
    kg.setze_selbst("vorhersage", {"ueberraschung_mittel": mittel(u), "trend": trend, "proben": len(u),
                                   "kontingenz_trefferquote": mittel(tr), "kontingenz_proben": len(tr),
                                   "kontingenzen": len(modell["kontingenzen"]),
                                   "fenster": modell["fenster"][-FENSTER_MAX:]})
    modell["ueberraschungen"], modell["treffer"] = u, tr
    kg.setze_selbst("vorhersage_modell", modell)


def schluessel(topic: str) -> str:
    return f"{topic}@{time.localtime().tm_hour // 6}"        # vier Tagesabschnitte


def ereignis(ev: dict):
    t, jetzt = ev["topic"], time.time()
    k = schluessel(t)
    r = modell["raten"].get(k, {"rate": 0.0, "zuletzt": jetzt})
    # erwartete Ereignisse pro Minute als gleitender Mittelwert über die Abstände
    abstand_min = max((jetzt - r["zuletzt"]) / 60, 1 / 60)
    erwartet = r["rate"]
    p = 1 - math.exp(-max(erwartet, 1e-3))                  # P(mindestens ein Ereignis pro Minute)
    ueber = min(1.0, -math.log(max(p, 1e-4)) / 9.2)           # normiert auf 0…1
    modell["raten"][k] = {"rate": round(0.9 * erwartet + 0.1 * (1 / abstand_min), 5), "zuletzt": jetzt}
    modell["ueberraschungen"].append(round(ueber, 3))
    modell.setdefault("im_fenster", []).append(ueber)
    if len(modell["im_fenster"]) >= FENSTER_GROESSE:          # abgeschlossenes Messfenster: Mittelwert festhalten
        modell.setdefault("fenster", []).append(round(sum(modell["im_fenster"]) / len(modell["im_fenster"]), 4))
        modell["fenster"], modell["im_fenster"] = modell["fenster"][-FENSTER_MAX:], []
    if ueber >= 0.7 and not t.startswith("skript."):
        lifespace.events.publish("vorhersage.ueberraschung", {"quelle": t, "staerke": round(ueber, 2)})
        lifespace.events.publish("ws.kandidat", {"typ": "vorhersage", "salienz": round(0.3 + 0.4 * ueber, 2),
                                                 "realitaet": "schlussfolgerung",
                                                 "inhalt": f"Unerwartet: {t} – damit habe ich jetzt nicht gerechnet."})
    # Kontingenzen: Folgen eigener Handlungen
    for h, zeit, vorhersage in list(offen):
        if jetzt - zeit > FOLGE_S:
            offen.remove((h, zeit, vorhersage))
            continue
        if t != h:
            folgen = modell["kontingenzen"].setdefault(h, {})
            folgen[t] = folgen.get(t, 0) + 1
            if vorhersage is not None:
                modell["treffer"].append(int(vorhersage == t))
            offen.remove((h, zeit, vorhersage))
    if t in HANDLUNGEN:
        folgen = modell["kontingenzen"].get(t) or {}
        vorhersage = max(folgen, key=folgen.get) if folgen else None
        offen.append((t, jetzt, vorhersage))


def main():
    lade()
    for muster in BEOBACHTET:
        lifespace.events.subscribe(muster, eingang.put)
    print("Vorhersage läuft.", flush=True)
    letzte_sicherung = 0.0
    while True:
        try:
            ev = eingang.get(timeout=60)
            ereignis(ev)
        except queue.Empty:
            pass
        except lifespace.LifespaceError as exc:
            print(f"Fehler: {exc}", flush=True)
        if time.time() - letzte_sicherung > 30:
            speichere()
            letzte_sicherung = time.time()


if __name__ == "__main__":
    main()
