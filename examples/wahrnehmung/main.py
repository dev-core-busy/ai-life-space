"""Wahrnehmung – visuelle Beobachtung bei Anlass (Bewegung) statt Dauerbeobachtung.

Kamerabilder werden nicht gespeichert, nur eine kurze Beschreibung geht als Ereignis an den Geist.
"""

import lifespace


def main():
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
