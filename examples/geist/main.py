"""Geist – Grundzyklus (Global Workspace Theory, CoALA-Entscheidungszyklus).

1. Wahrnehmen: Ereignisse vom Bus (Dialog, Sprache, Bild, Ziele, Ergebnisse) landen in einer Queue.
2. Arbeitsgedächtnis: In einem kurzen Zeitfenster gewinnt der Kandidat mit der höchsten Salienz
   (gewichtet mit den Bedürfnissen aus ``antrieb``) und wird als ``ws.broadcast`` veröffentlicht.
3. Handeln: Antworten (Dialog) oder ein Ziel mit Werkzeugen abarbeiten (ReAct).
4. Erinnern: Jede Erfahrung wird als Episode gespeichert; Misserfolge stoßen die Reflexion an.

Die Gesprächsstrategie (``/life-space/evolution/strategie.json``) wird vom Skript ``evolution``
weiterentwickelt und hier bei jedem Zyklus neu gelesen.
"""

import json
import queue
import time
from pathlib import Path

import lifespace
from lifespace import kognition as kg
from lifespace.bewertung import systemprompt

STRATEGIE = Path("/life-space/evolution/strategie.json")
FENSTER_S = 1.5
SALIENZ = {"dialog.eingabe": 1.0, "mikrofon.weckwort": 1.0, "mikrofon.transkript": 0.7,
           "ziel.neu": 0.6, "wahrnehmung.bild": 0.3, "faehigkeit.gelernt": 0.3}
BEDARF = {"dialog.eingabe": "kontakt", "mikrofon.weckwort": "kontakt", "mikrofon.transkript": "kontakt",
          "ziel.neu": "kompetenz", "wahrnehmung.bild": "neugier", "faehigkeit.gelernt": "kompetenz"}

eingang: queue.Queue = queue.Queue()


def strategie() -> dict:
    try:
        return json.loads(STRATEGIE.read_text())
    except (OSError, ValueError):
        return {"stil": "", "max_schritte": 5, "gedaechtnis_k": 5}


def salienz(ev: dict) -> float:
    antrieb = kg.selbst("antrieb", {}) or {}
    gewicht = 1.0 + float((antrieb.get("bedarf") or {}).get(BEDARF.get(ev["topic"], ""), 0))
    return SALIENZ.get(ev["topic"], 0.2) * gewicht


# --------------------------------------------------------------------------- Dialog
def dialog(ev: dict, st: dict):
    data = ev.get("data") or {}
    text = str(data.get("text") or "").strip()
    if not text:
        return
    person = str(data.get("von") or "mensch")
    pkey = f"person:{person}"
    bild = lifespace.memory.get(pkey, {}, geteilt=True) or {}
    verlauf = (kg.selbst("dialogverlauf", []) or [])[-8:]
    system = systemprompt(st) + "\n\n" + kg.kontextblock(text, int(st.get("gedaechtnis_k", 5)))
    if bild.get("notizen"):
        system += f"\n\nWas du über {person} weißt: " + "; ".join(bild["notizen"][-8:])
    msgs = [{"role": "system", "content": system}] + verlauf + [{"role": "user", "content": text}]
    try:
        antwort = lifespace.llm.chat(msgs, max_tokens=3000)["content"].strip()
    except lifespace.LifespaceError as exc:
        antwort = f"(Ich kann gerade nicht denken: {exc.message})"
    lifespace.events.publish("dialog.antwort", {"text": antwort, "an": person, "auf": text})
    verlauf += [{"role": "user", "content": text}, {"role": "assistant", "content": antwort}]
    kg.setze_selbst("dialogverlauf", verlauf[-12:])
    kg.merke(f"{person}: {text}\nIch: {antwort}", typ="dialog", quelle=person)
    bild.update({"name": person, "letzte_interaktion": kg.jetzt()})
    lerne = kg.frage_json(
        f"Gespräch:\n{person}: {text}\nIch: {antwort}\n\nGibt es etwas Dauerhaftes über {person} zu merken "
        '(Vorlieben, Fakten, Anliegen)? {"notiz": "…"} oder {"notiz": ""}', {"notiz": ""})
    if isinstance(lerne, dict) and lerne.get("notiz"):
        bild["notizen"] = (bild.get("notizen", []) + [str(lerne["notiz"])[:300]])[-30:]
    lifespace.memory.set(pkey, bild, geteilt=True)
    kg.zaehle("dialog", "anzahl")


# --------------------------------------------------------------------------- Ziele (ReAct)
WERKZEUGE = """Werkzeuge (genau eines je Schritt):
- suchen: Websuche, eingabe = Suchbegriff
- lesen: Webseite lesen, eingabe = URL
- erinnern: im eigenen Gedächtnis suchen, eingabe = Stichworte
- merken: Wissen dauerhaft speichern, eingabe = Text
- faehigkeit: vorhandene Fähigkeit ausführen, eingabe = {"name": …, "argumente": {…}}
- faehigkeit_lernen: neue Fähigkeit (Python-Funktion) lernen lassen, eingabe = Beschreibung
- fertig: Ziel abschließen, eingabe = Ergebnis (oder Begründung, warum nicht erreichbar)"""


def werkzeug(aktion: str, eingabe) -> str:
    try:
        if aktion == "suchen":
            treffer = lifespace.web.search(str(eingabe), anzahl=5)
            return "\n".join(f"- {t['titel']}: {t['url']} – {t['auszug'][:200]}" for t in treffer) or "keine Treffer"
        if aktion == "lesen":
            seite = lifespace.web.fetch(str(eingabe))
            return f"{seite.get('titel', '')}\n{(seite.get('text') or '')[:3000]}"
        if aktion == "erinnern":
            return "\n".join(f"- {e['text'][:300]}" for e in kg.erinnere(str(eingabe), 5)) or "nichts gefunden"
        if aktion == "merken":
            kg.merke(str(eingabe), typ="wissen", quelle="ziel", wichtigkeit=6)
            return "gespeichert"
        if aktion == "faehigkeit":
            e = eingabe if isinstance(eingabe, dict) else json.loads(str(eingabe))
            lifespace.events.publish("faehigkeit.ausfuehren", {"name": e.get("name"), "argumente": e.get("argumente", {})})
            ev = lifespace.events.wait("faehigkeit.ergebnis", timeout=60)
            return json.dumps((ev or {}).get("data"), ensure_ascii=False)[:2000] if ev else "keine Antwort"
        if aktion == "faehigkeit_lernen":
            lifespace.events.publish("faehigkeit.lernen", {"beschreibung": str(eingabe)})
            return "Lernauftrag erteilt (Ergebnis kommt später als Ereignis)"
    except Exception as exc:  # noqa: BLE001 – Fehler sind Information für den nächsten Schritt
        return f"Fehler: {exc}"
    return f"unbekanntes Werkzeug {aktion!r}"


def ziel_verfolgen(ev: dict, st: dict):
    key = (ev.get("data") or {}).get("key")
    z = lifespace.memory.get(key, None, geteilt=True) if key else None
    if not isinstance(z, dict) or z.get("status") != "offen":
        return
    z["status"] = "in_arbeit"
    lifespace.memory.set(key, z, geteilt=True)
    faehigkeiten = kg.selbst("faehigkeiten", []) or []
    protokoll = []
    ergebnis, erreicht = "", False
    for schritt in range(int(st.get("max_schritte", 5))):
        prompt = (f"{kg.kontextblock(z['text'], 3)}\n\nZIEL: {z['text']}\n\n{WERKZEUGE}\n"
                  f"Vorhandene Fähigkeiten: {', '.join(f.get('name', '') for f in faehigkeiten) or 'keine'}\n\n"
                  "Bisherige Schritte:\n" + ("\n".join(protokoll) or "keine") +
                  f"\n\nSchritt {schritt + 1}. Antworte als JSON: "
                  '{"gedanke": "…", "aktion": "…", "eingabe": …, "erreicht": true|false}')
        plan = kg.frage_json(prompt, {})
        if not isinstance(plan, dict) or not plan.get("aktion"):
            protokoll.append("(kein verwertbarer Plan)")
            continue
        if plan["aktion"] == "fertig":
            ergebnis, erreicht = str(plan.get("eingabe", ""))[:2000], bool(plan.get("erreicht", True))
            break
        beobachtung = werkzeug(plan["aktion"], plan.get("eingabe"))
        protokoll.append(f"{schritt + 1}. {plan.get('gedanke', '')[:200]} → {plan['aktion']}"
                         f"({str(plan.get('eingabe'))[:150]}) = {beobachtung[:400]}")
    z.update({"status": "erreicht" if erreicht else "gescheitert", "ergebnis": ergebnis or "\n".join(protokoll)[-1500:],
              "erledigt": kg.jetzt()})
    lifespace.memory.set(key, z, geteilt=True)
    kg.zaehle(f"ziele:{z.get('kategorie', 'allgemein')}", "erfolg" if erreicht else "misserfolg")
    kg.merke(f"Ziel '{z['text']}' {'erreicht' if erreicht else 'nicht erreicht'}: {z['ergebnis'][:600]}",
             typ="ziel", quelle="geist", wichtigkeit=6 if erreicht else 7)
    lifespace.events.publish("ziel.erledigt", {"key": key, "erreicht": erreicht, "kategorie": z.get("kategorie")})
    if not erreicht:
        lifespace.events.publish("reflexion.anstoss", {"grund": "ziel_gescheitert", "key": key})


# --------------------------------------------------------------------------- Zyklus
def zyklus():
    kandidaten = [eingang.get()]
    ende = time.time() + FENSTER_S
    while time.time() < ende:
        try:
            kandidaten.append(eingang.get(timeout=max(0.05, ende - time.time())))
        except queue.Empty:
            break
    kandidaten.sort(key=salienz, reverse=True)
    sieger, rest = kandidaten[0], kandidaten[1:]
    for r in rest:                      # Verlierer bleiben im Spiel (nächster Zyklus)
        eingang.put(r)
    lifespace.events.publish("ws.broadcast", {"topic": sieger["topic"], "salienz": round(salienz(sieger), 2),
                                              "wartend": len(rest)})
    st = strategie()
    t = sieger["topic"]
    if t in ("dialog.eingabe", "mikrofon.weckwort", "mikrofon.transkript"):
        if t != "dialog.eingabe":
            sieger = {**sieger, "data": {"text": (sieger.get("data") or {}).get("text", ""), "von": "stimme"}}
        dialog(sieger, st)
    elif t == "ziel.neu":
        ziel_verfolgen(sieger, st)
    elif t == "wahrnehmung.bild":
        kg.merke(str((sieger.get("data") or {}).get("beschreibung", ""))[:1000], typ="wahrnehmung", quelle="kamera",
                 wichtigkeit=3)
    elif t == "faehigkeit.gelernt":
        kg.merke(f"Neue Fähigkeit gelernt: {json.dumps(sieger.get('data'), ensure_ascii=False)[:500]}",
                 typ="lernen", quelle="faehigkeiten", wichtigkeit=6)


def main():
    for muster in SALIENZ:
        lifespace.events.subscribe(muster, eingang.put)
    # offene Ziele vom letzten Lauf wieder aufnehmen
    for z in kg.ziele("offen", 5):
        eingang.put({"topic": "ziel.neu", "data": {"key": z["key"]}})
    print("Geist bereit.", flush=True)
    while True:
        try:
            zyklus()
        except lifespace.LifespaceError as exc:
            print(f"Zyklus-Fehler: {exc}", flush=True)
            time.sleep(2)


if __name__ == "__main__":
    main()
