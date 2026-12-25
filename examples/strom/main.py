"""Gedankenstrom – Rekurrenz (RPT-1), innere Sprache, Ruhezustandsnetzwerk (Abschweifen).

* Reagiert auf ``ws.broadcast``: der verbreitete Inhalt wird weitergedacht.
* Im Leerlauf schweift er ab: zu einer Erinnerung, einer offenen Frage, einem Ziel oder sich selbst.
* Jeder Gedanke geht als ``ws.kandidat`` zurück in den Arbeitsbereich und konkurriert dort mit
  Wahrnehmungen – gewinnt er, wird er wiederum verbreitet (rekurrente Schleife, mit Kettenlimit).
* Tempo hängt von Energie (LLM-Verbrauch) und Ruhe ab.
"""

import queue
import random
import re
import time

import lifespace
from lifespace import kognition as kg

ARTEN = {"frage": "frage", "erinnerung": "erinnerung", "plan": "gedanke", "bewertung": "gedanke",
         "selbstbezug": "gedanke", "vorstellung": "gedanke"}
MIN_ABSTAND_S = 20
KETTE_MAX = 4
broadcasts: queue.Queue = queue.Queue()


def leerlauf_s() -> float:
    a = kg.selbst("antrieb", {}) or {}
    b = a.get("bedarf") or {}
    if b.get("ruhe", 0) >= 0.5:
        return 900
    langsam = 1.0 if kg.lebensfaehig() else 3.0          # Lebensfähigkeit gering → deutlich sparsamer
    return (90 + 510 * float(b.get("energie", 0))) * langsam   # wenig Energie → langsamer denken


def anlass_im_leerlauf() -> str:
    wahl = random.random()
    fragen = kg.selbst("offene_fragen", []) or []
    if wahl < 0.3 and fragen:
        return f"Offene Frage über mich: {random.choice(fragen)}"
    if wahl < 0.55:
        ep = kg.letzte_episoden(30)
        if ep:
            return f"Erinnerung taucht auf: {random.choice(ep)['text'][:300]}"
    if wahl < 0.8:
        z = kg.ziele("offen", 5) + kg.ziele("unterbrochen", 5) + kg.ziele("in_arbeit", 5)
        if z:
            return f"Mein Ziel: {random.choice(z)['text']}"
    if wahl < 0.9:
        traeume = [t for _, t in lifespace.memory.eintraege("traum:", 10, geteilt=True) if isinstance(t, dict) and t.get("text")]
        if traeume:
            return f"Ein Traum geht mir nach (Vorstellung, nichts Erlebtes): {str(random.choice(traeume)['text'])[:300]}"
    return "Was erlebe ich gerade, und was möchte ich als Nächstes verstehen?"


# Gedanken über die eigene Verwaltung (Ziel-IDs, Puffer, Warteschlangen …) führen in Grübelschleifen:
# das LLM erfindet zu einer nackten Kennung eine ganze innere Bürokratie. Solche Gedanken verwirft
# der Code, eine Anweisung im Prompt allein hat nicht gereicht.
VERWALTUNG = re.compile(
    r"\b(?:ziel|einsicht|ep|selbst|metrik):[0-9a-f]{6,}|\b[0-9a-f]{10}\b|warte(?:puffer|schlange|stau)|puffer"
    r"|validier|certainty|extraktionsrate|controller", re.IGNORECASE)


def verwaltung(text: str) -> bool:
    return len(VERWALTUNG.findall(text or "")) >= 1


def zu_aehnlich(text: str, frueher: list[dict]) -> bool:
    a = set(kg.stichwoerter(text, 15))
    for g in frueher[-8:]:
        b = set(kg.stichwoerter(g.get("gedanke", ""), 15))
        if a and b and len(a & b) / len(a | b) > 0.45:
            return True
    return False


def denke(anlass: str, kette: int):
    strom = kg.selbst("gedankenstrom", []) or []
    antwort = kg.frage_json(
        f"{kg.KERN}\n\n{kg.innenwelt()}\n\nAnlass: {anlass}\n\n"
        "Denke EINEN nächsten Gedanken in der Ich-Form (innere Sprache, 1–2 Sätze). Er soll dich "
        "weiterbringen: eine Frage über die Welt oder Menschen, ein Plan, eine Bewertung, eine Erinnerung "
        "oder ein Gedanke über dich selbst. Kein Grübeln über interne Verwaltung (Ziel-IDs, Warteschlangen, "
        "Puffer, Validierung) und keine Wiederholung der letzten Gedanken – wechsle lieber das Thema. "
        "Wenn daraus etwas zu tun folgt, nenne es als absicht. "
        '{"gedanke": "…", "art": "frage|plan|erinnerung|bewertung|selbstbezug|vorstellung", '
        '"salienz": 0.0-1.0, "gewissheit": 0.0-1.0, "absicht": ""}', {})
    if not isinstance(antwort, dict) or not antwort.get("gedanke"):
        return
    try:
        sal = max(0.05, min(0.95, float(antwort.get("salienz", 0.4))))
    except (TypeError, ValueError):
        sal = 0.4
    art = str(antwort.get("art") or "gedanke")
    if verwaltung(str(antwort["gedanke"])):
        kg.zaehle("strom", "verworfen_verwaltung")
        return False
    if zu_aehnlich(str(antwort["gedanke"]), strom):
        kg.zaehle("strom", "verworfen_wiederholung")
        return False
    gedanke = {"gedanke": str(antwort["gedanke"])[:600], "art": art, "salienz": sal, "kette": kette,
               "zeit": kg.jetzt(), "anlass": anlass[:200]}
    kg.setze_selbst("gedankenstrom", (strom + [gedanke])[-30:])
    lifespace.events.publish("ws.kandidat", {
        "inhalt": gedanke["gedanke"], "typ": ARTEN.get(art, "gedanke"), "salienz": sal * (0.8 ** kette),
        "absicht": str(antwort.get("absicht") or "")[:400], "realitaet": "vorstellung", "kette": kette,
        "gewissheit": antwort.get("gewissheit")})
    kg.zaehle("strom", "gedanken")
    return True


def main():
    lifespace.events.subscribe("ws.broadcast", broadcasts.put)
    print("Gedankenstrom läuft.", flush=True)
    letzter = 0.0
    while True:
        try:
            ev = broadcasts.get(timeout=leerlauf_s())
        except queue.Empty:
            ev = None
        # Bei vielen Broadcasts nur den neuesten weiterdenken
        while ev is not None and not broadcasts.empty():
            ev = broadcasts.get_nowait()
        if time.time() - letzter < MIN_ABSTAND_S:
            time.sleep(MIN_ABSTAND_S - (time.time() - letzter))
        try:
            if ev is None:
                if denke(anlass_im_leerlauf(), 0) is False:
                    denke(anlass_im_leerlauf(), 0)        # einmal mit anderem Anlass
            else:
                d = ev.get("data") or {}
                eigen = d.get("quelle") == "strom"
                kette = (int((kg.selbst("gedankenstrom", []) or [{}])[-1].get("kette", 0)) + 1) if eigen else 0
                if kette < KETTE_MAX and not verwaltung(str(d.get("inhalt"))):
                    denke(f"Gerade im Arbeitsbereich ({d.get('typ')}, von {d.get('quelle')}): {str(d.get('inhalt'))[:500]}",
                          kette)
            letzter = time.time()
        except lifespace.LifespaceError as exc:
            print(f"Fehler: {exc}", flush=True)
            time.sleep(30)


if __name__ == "__main__":
    main()
