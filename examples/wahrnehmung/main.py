"""Wahrnehmung – visuelle Beobachtung bei Anlass (Bewegung) statt Dauerbeobachtung.

Kamerabilder werden nicht gespeichert, nur eine kurze Beschreibung geht als Ereignis an den Geist.
"""

import time

import lifespace
from lifespace import kognition as kg

MIN_ABSTAND_S = 180          # Bewegung meldet die Kamera alle paar Sekunden – nicht jedes Mal ein Vision-Aufruf


def main():
    bedarf = (kg.selbst("antrieb", {}) or {}).get("bedarf") or {}
    if bedarf.get("ruhe", 0) >= 0.5 or bedarf.get("energie", 0) >= 0.8:
        return
    if time.time() - float(kg.selbst("wahrnehmung_letzte", 0) or 0) < MIN_ABSTAND_S:
        return
    kg.setze_selbst("wahrnehmung_letzte", time.time())
    try:
        bild = lifespace.kamera.foto()
    except lifespace.LifespaceError as exc:
        print(f"Keine Kamera: {exc.message}", flush=True)
        return
    beschreibung = lifespace.llm.see(bild, "Beschreibe in einem Satz sachlich, was auf dem Bild zu sehen ist "
                                           "und was sich vermutlich gerade bewegt hat.")
    lifespace.events.publish("wahrnehmung.bild", {"beschreibung": beschreibung.strip()[:600]})


if __name__ == "__main__":
    main()
