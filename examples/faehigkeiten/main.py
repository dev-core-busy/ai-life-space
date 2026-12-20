"""Fähigkeiten – prozedurales Gedächtnis (Voyager-Fähigkeitenbibliothek, Agent Skills).

Dienst, der dauerhaft läuft:
* ``faehigkeit.ausfuehren`` {name, argumente} → ``faehigkeit.ergebnis``
* ``faehigkeit.lernen`` {beschreibung, verbessern?, auftrag?} → das LLM schreibt eine Fähigkeit samt Test (oder
  verbessert eine vorhandene); übernommen wird sie nur über ``propose_change``: der Controller prüft mit test.py
  (gesperrt), ob der Messwert steigt – eine neue Fähigkeit zählt 1, eine Verbesserung muss mehr nachweisen
  (zusätzliche aussagekräftige Prüfungen). Ergebnis: ``faehigkeit.gelernt`` bzw. ``faehigkeit.abgelehnt`` (mit
  ``auftrag``). Fähigkeiten dürfen alles, was der Controller zulässt: ``lifespace.web``, ``lifespace.llm``,
  installierte Pakete. Fast gleiche neue Fähigkeiten werden abgelehnt (live: 74 Fähigkeiten, viele doppelt).
* ``faehigkeit.uebernehmen`` {name, code, beschreibung, herkunft} → Fähigkeit eines anderen Geistes (Verbund):
  derselbe Weg wie beim Lernen – Syntax, Test in der Probe-Sandbox, ggf. Freigabe durch den Menschen.
Die Liste der Fähigkeiten steht für andere Module unter ``selbst:faehigkeiten``.

Kaputte Fähigkeiten werden abgeschaltet: nach ``FEHLER_MAX`` Fehlern bzw. ``LEER_MAX`` leeren Ergebnissen
in Folge schaltet der Controller sie über ``lifespace.self.retire`` ab (gesichert, nach ``abgeschaltet/``
verschoben, in der Liste der Selbständerungen sichtbar und zurücknehmbar) – live liefen Ziele sonst Schritt
um Schritt gegen dieselbe defekte Fähigkeit. Ein brauchbares Ergebnis setzt die Zähler zurück.
"""

import ast
import importlib.util
import queue
import re
import threading
from pathlib import Path

import lifespace
from lifespace import kognition as kg

SKILLS = Path("skills")
FEHLER_MAX = 3
LEER_MAX = 5
AUSFUEHREN_S = 90           # Fähigkeiten dürfen das Netz und das LLM nutzen – das dauert
AEHNLICH = 0.5              # Stichwort-Überlappung der Beschreibung, ab der eine neue Fähigkeit als doppelt gilt
# Code samt Denken in EINEM Aufruf. Live (JSON mit eingebettetem Code, 8000 Tokens, leer → Wiederholung mit 16000):
# 26 von 38 Aufrufen abgeschnitten, je 4–10 min – das LLM war so ausgelastet, dass der Geist keinem mehr antwortete.
CODE_TOKENS = 16000
CODE_ZEILEN = 150
CODE_BLOCK = re.compile(r"```(?:python|py)?[ \t]*\n(.*)\n[ \t]*```", re.S)   # gierig: ``` im Code schadet nicht
auftraege: queue.Queue = queue.Queue()


def laden(name: str):
    pfad = SKILLS / f"{name}.py"
    if not re.fullmatch(r"[a-z][a-z0-9_]{1,40}", name or "") or not pfad.is_file():
        raise ValueError(f"Fähigkeit {name!r} gibt es nicht")
    spec = importlib.util.spec_from_file_location(f"skill_{name}", pfad)
    modul = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(modul)
    return modul


def verzeichnis() -> list[dict]:
    out = []
    for p in sorted(SKILLS.glob("*.py")):
        if p.name.startswith("_"):
            continue
        try:
            beschreibung = laden(p.stem).BESCHREIBUNG
        except (Exception, KeyboardInterrupt):  # noqa: BLE001 – eine kaputte Fähigkeit (live: numpy-Import brach mit
            continue                           # SIGINT ab) darf nicht alle anderen mitreißen
        out.append({"name": p.stem, "beschreibung": str(beschreibung)[:200]})
    kg.setze_selbst("faehigkeiten", out)
    return out


def leer(wert) -> bool:
    """Kein verwertbarer Inhalt: None, leere Sammlung/Text oder ein dict, dessen Werte alle leer bzw. 0 sind
    (z. B. ``{"score": 0.0, "n": 0}``). ``False`` ist eine echte Antwort, kein leeres Ergebnis."""
    if isinstance(wert, bool):
        return False
    if wert is None or (isinstance(wert, (int, float)) and wert == 0) or (
            isinstance(wert, (str, list, tuple, dict, set)) and not wert):
        return True
    if isinstance(wert, dict):
        return all(leer(v) for v in wert.values())
    return False


def bilanz(name: str, ergebnis: dict) -> str | None:
    """Zählt Fehler und leere Ergebnisse in Folge; liefert den Grund, wenn die Fähigkeit abzuschalten ist."""
    stand = lifespace.memory.get(f"bilanz:{name}", {}) or {}
    stand = stand if isinstance(stand, dict) else {}
    if ("fehler" in ergebnis or leer(ergebnis.get("ergebnis"))) and not (
            kg.eingeschaltet("llm") and kg.eingeschaltet("internet")):
        return None                              # vom Menschen abgeschaltet – nicht der Fähigkeit anlasten
    if "fehler" in ergebnis:
        stand = {"fehler": int(stand.get("fehler", 0)) + 1, "leer": 0}
    elif leer(ergebnis.get("ergebnis")):
        stand = {"fehler": 0, "leer": int(stand.get("leer", 0)) + 1}
    else:
        stand = {"fehler": 0, "leer": 0}
    lifespace.memory.set(f"bilanz:{name}", stand)
    if stand["fehler"] >= FEHLER_MAX:
        return f"{stand['fehler']} Fehler in Folge (zuletzt: {ergebnis.get('fehler')})"
    if stand["leer"] >= LEER_MAX:
        return f"{stand['leer']} leere Ergebnisse in Folge"
    return None


def abschalten(name: str, grund: str) -> bool:
    try:
        lifespace.self.retire([f"skills/{name}.py"], grund=f"Fähigkeit {name}: {grund}")
    except lifespace.LifespaceError as exc:
        print(f"Fähigkeit {name} konnte nicht abgeschaltet werden: {exc}", flush=True)
        return False
    lifespace.memory.set(f"bilanz:{name}", {})
    verzeichnis()
    kg.zaehle("faehigkeiten", "abgeschaltet")
    kg.merke(f"Fähigkeit {name} abgeschaltet: {grund}. Bei Bedarf neu und besser lernen.", typ="lernen",
             quelle="faehigkeiten", wichtigkeit=6)
    lifespace.events.publish("faehigkeit.abgeschaltet", {"name": name, "grund": grund})
    print(f"Fähigkeit {name} abgeschaltet: {grund}", flush=True)
    return True


def ausfuehren(daten: dict):
    name = str(daten.get("name") or "")
    ergebnis: dict = {}

    def lauf():
        try:
            argumente = daten.get("argumente") if isinstance(daten.get("argumente"), dict) else {}
            ergebnis["ergebnis"] = laden(name).ausfuehren(**argumente)
        except (Exception, KeyboardInterrupt) as exc:  # noqa: BLE001 – zählt als Fehler (→ ggf. abgeschaltet)
            ergebnis["fehler"] = f"{type(exc).__name__}: {exc}"[:300]

    t = threading.Thread(target=lauf, daemon=True)
    t.start()
    t.join(AUSFUEHREN_S)
    if t.is_alive():
        ergebnis = {"fehler": f"Zeitüberschreitung ({AUSFUEHREN_S} s)"}
    kg.zaehle("faehigkeiten", "ausgefuehrt")
    # Nur vorhandene Fähigkeiten bewerten – ein falscher Name ist ein Fehler des Aufrufers
    if re.fullmatch(r"[a-z][a-z0-9_]{1,40}", name) and (SKILLS / f"{name}.py").is_file():
        if (grund := bilanz(name, ergebnis)) and abschalten(name, grund):
            ergebnis["abgeschaltet"] = f"Diese Fähigkeit wurde abgeschaltet ({grund}) – nicht erneut aufrufen."
    lifespace.events.publish("faehigkeit.ergebnis", {"name": name, "auftrag": daten.get("auftrag"), **ergebnis})


VORLAGE = '''import lifespace          # nur falls gebraucht: Netz, LLM, Gedächtnis über den Controller

BESCHREIBUNG = "…"


def ausfuehren(**argumente) -> dict:
    ...


def test():
    assert …
    assert …
'''
REGELN = ("Regeln: benannte Argumente mit Standardwerten, Rückgabe als dict; nennt der Auftrag Argumente, Rückgabefelder oder "
          "Formate, gelten genau diese. Erlaubt ist alles, was der Controller "
          "zulässt: lifespace.web.fetch(url) (dict mit 'text', 'titel'), lifespace.web.search(text, anzahl=5) (Liste "
          "mit 'titel', 'url', 'auszug'), lifespace.llm.ask(text), lifespace.memory, alle installierten Python-Pakete "
          "(fehlende installiert lifespace.packages.install('name')). test() prüft die eigene Logik verlässlich OHNE "
          "Netz und LLM (feste Beispieldaten, z. B. die Auswertung einer mitgelieferten HTML- oder JSON-Probe) mit "
          "mindestens zwei aussagekräftigen assert. ausfuehren() darf höchstens "
          f"{AUSFUEHREN_S} s brauchen.")


def code_anfragen(prompt: str, mit_kopf: bool) -> tuple[dict, str, str]:
    """(Kopf, Quelltext, Grund des Scheiterns). Der Quelltext steht als Python-Block, nicht in einem JSON-Feld:
    dort kostet jedes \\n und \\" Tokens, und ein abgeschnittenes JSON ist ganz verloren. Ein Aufruf mit festem
    Budget und keine Wiederholung – eine zu lange Antwort wird gemeldet, nicht noch einmal teuer erzeugt."""
    form = ("Antworte in genau dieser Form: zuerst eine Zeile JSON "
            '{"name": "snake_case_name", "verbessern": ""}, darunter der vollständige Modulquelltext in einem '
            "einzigen ```python-Block." if mit_kopf else
            "Antworte nur mit dem vollständigen neuen Modulquelltext in einem einzigen ```python-Block.")
    try:
        r = lifespace.llm.chat([{"role": "user", "content": f"{prompt}\n\nHalte das Modul knapp (höchstens "
                                                            f"{CODE_ZEILEN} Zeilen). {form}"}], max_tokens=CODE_TOKENS)
    except Exception as exc:  # noqa: BLE001 – Token-Limit, LLM nicht erreichbar: Lernauftrag scheitert, Dienst läuft
        return {}, "", f"LLM nicht verfügbar: {getattr(exc, 'message', exc)}"[:300]
    text = str(r.get("content") or "")
    m = CODE_BLOCK.search(text)
    kopf = kg.json_aus(text[:m.start()] if m else text, {})
    kopf = kopf if isinstance(kopf, dict) else {}
    if m:
        return kopf, m.group(1), ""
    if isinstance(kopf.get("code"), str) and kopf["code"].strip():        # altes Format (Code im JSON) geht auch
        return kopf, kopf["code"], ""
    if r.get("stop_reason") in ("length", "max_tokens"):
        return kopf, "", (f"Antwort abgeschnitten (über {CODE_TOKENS} Tokens) – die Fähigkeit kleiner fassen "
                          "oder in Teile zerlegen")
    return kopf, "", "keine Antwort mit Quelltext"


def programmieren(prompt: str, dateien: dict, erlaubt, schritte: int = 24) -> tuple[str, str, str] | None:
    """(Name, Quelltext, Grund) – das LLM schreibt das Modul in der Werkstatt, führt es aus und berichtigt sich, bis
    ``test.py`` besteht. ``None``: geht hier nicht (keine Werkzeugaufrufe, keine Werkstatt) – dann wie früher in einem Zug."""
    pruefdatei = Path("test.py").read_text()

    def pruefen(fertige: dict, ausgabe: str, _) -> str:
        geaendert = {p: c for p, c in fertige.items() if dateien.get(p) != c}
        if len(geaendert) != 1:
            return (f"Es muss genau eine Datei skills/<name>.py neu bzw. geändert sein, es sind {len(geaendert)}: "
                    f"{', '.join(sorted(geaendert)) or 'keine'}")
        pfad, code = next(iter(geaendert.items()))
        name = Path(pfad).stem
        if (grund := erlaubt(name, code)):
            return grund
        zeile = next((z for z in ausgabe.splitlines() if z.split()[1:2] == [f"{name}:"]), "")
        return "" if zeile.startswith("OK ") else f"test.py meldet: {zeile or 'nichts zu dieser Fähigkeit'}"

    erg = lifespace.programmierer.arbeite(
        prompt + f"\n\nHalte das Modul knapp (höchstens {CODE_ZEILEN} Zeilen). Probiere ausfuehren() vor der Abgabe auch wirklich "
        "aus – mit echten Daten, wenn sie Netz oder LLM nutzt. python test.py lädt jede Datei in skills/, ruft test() auf und verlangt "
        "mindestens zwei assert; lesen musst du sie nicht, ändern darfst du sie nicht. Im Modul selbst wird test() nicht aufgerufen. "
        "Einzelne Aufrufe: python -c 'from skills.name import ausfuehren; print(ausfuehren(…))'",
        dateien, abgabe=["skills/*.py"], pruefbefehl="python test.py", pruefen=pruefen, fest={"test.py": pruefdatei},
        schritte=schritte, laufend_pruefen=True, sdk=("memory:get,set,keys,search", "web", "llm:ask", "packages:install"))
    print(f"Programmiert: {erg['status']} nach {erg['schritte']} Schritten, {erg['tokens']} Tokens, {erg['dauer_s']} s "
          f"{erg['grund'][:200]}", flush=True)
    if erg["status"] in ("ohne_werkzeuge", "werkstatt"):
        return None
    if erg["status"] == "llm":
        return "", "", f"LLM nicht verfügbar: {erg['grund']}"[:300]
    if erg["status"] != "fertig":
        return "", "", f"nicht fertig geworden: {erg['grund']}"[:400]
    pfad, code = next((p, c) for p, c in erg["dateien"].items() if dateien.get(p) != c)
    return Path(pfad).stem, code, ""


def ablehnen(name: str, beschreibung: str, auftrag: str, grund: str):
    lifespace.events.publish("faehigkeit.abgelehnt", {"name": name, "beschreibung": beschreibung, "grund": grund,
                                                      **({"auftrag": auftrag} if auftrag else {})})
    kg.zaehle("faehigkeiten", "ohne_code")


def beschreibung_aus(code: str) -> str:
    try:
        for n in ast.parse(code).body:
            if isinstance(n, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "BESCHREIBUNG" for t in n.targets) \
                    and isinstance(n.value, ast.Constant) and isinstance(n.value.value, str):
                return n.value.value
    except SyntaxError:
        pass
    return ""


def doppelt(name: str, code: str, vorhanden: list[dict]) -> str | None:
    """Name einer vorhandenen Fähigkeit, die fast dasselbe beschreibt – ``None``, wenn die neue eigenständig ist."""
    a = set(kg.stichwoerter(f"{name.replace('_', ' ')} {beschreibung_aus(code)}", 10))
    for f in vorhanden:
        b = set(kg.stichwoerter(f"{f['name'].replace('_', ' ')} {f.get('beschreibung', '')}", 10))
        if a and b and len(a & b) / len(a | b) >= AEHNLICH:
            return f["name"]
    return None


def passende(beschreibung: str, vorhanden: list[dict]) -> str:
    """Name einer vorhandenen Fähigkeit, die das Gewünschte schon fast kann („“ = keine). Die Frage kostet wenig und kommt
    VOR dem Programmieren – sonst fiele die Doppelung erst nach vielen Schritten auf."""
    if not vorhanden:
        return ""
    erg = kg.frage_json(
        f"Gewünscht ist die Fähigkeit: {beschreibung}\n\nVorhandene Fähigkeiten:\n"
        + "\n".join(f"- {f['name']}: {f['beschreibung'][:90]}" for f in vorhanden[-80:])
        + "\n\nTut eine davon schon fast dasselbe, sodass man besser sie erweitert? Im Zweifel nein.\n"
        '{"verbessern": "<Name oder leer>"}', {})
    name = str(erg.get("verbessern") or "").strip() if isinstance(erg, dict) else ""
    return name if any(f["name"] == name for f in vorhanden) else ""


def lernen(daten: dict):
    beschreibung = str(daten.get("beschreibung") or "").strip()[:800]
    auftrag = str(daten.get("auftrag") or "")[:40]
    verbessern = str(daten.get("verbessern") or "").strip()
    if not beschreibung:
        return
    vorhanden = verzeichnis()
    if re.fullmatch(r"[a-z][a-z0-9_]{1,40}", verbessern) and (SKILLS / f"{verbessern}.py").is_file():
        alt = (SKILLS / f"{verbessern}.py").read_text()[:12000]
        auftragstext = (
            f"Verbessere die Fähigkeit {verbessern}: {beschreibung}\n\nBisheriger Quelltext:\n{alt}\n\n{REGELN} "
            "Übernommen wird die Verbesserung nur, wenn ihr Test danach weiter besteht und MEHR nachweist als vorher "
            "(zusätzliche aussagekräftige assert für das neue Verhalten). Name und Aufruf bleiben gleich.")
        erg = programmieren(
            f"{auftragstext}\n\nSie liegt in skills/{verbessern}.py – ändere diese Datei.",
            {f"skills/{verbessern}.py": (SKILLS / f"{verbessern}.py").read_text()},
            lambda n, _: "" if n == verbessern else f"Nur skills/{verbessern}.py ändern")
        _, code, grund = erg or code_anfragen(auftragstext, False)
        if grund:
            ablehnen(verbessern, beschreibung, auftrag, grund)
            return
        einreichen(verbessern, code, beschreibung, f"Fähigkeit {verbessern} verbessert: {beschreibung}",
                   auftrag=auftrag, ersetzen=True)
        return
    if (ziel := passende(beschreibung, vorhanden)) and not daten.get("_umgeleitet"):
        lernen({**daten, "verbessern": ziel, "_umgeleitet": True})
        return
    kopf = f"Schreibe eine neue Fähigkeit als Python-Modul: {beschreibung}\n\n"
    liste = "\n".join(f"- {f['name']}: {f['beschreibung'][:90]}" for f in vorhanden[-80:])

    def erlaubt(n: str, quelltext: str) -> str:
        if not re.fullmatch(r"[a-z][a-z0-9_]{1,40}", n) or (SKILLS / f"{n}.py").exists():
            return f"Der Name {n} ist ungültig oder schon vergeben – wähle einen anderen Dateinamen"
        return ""
    erg = programmieren(f"{kopf}Lege sie als skills/<name>.py an; den Namen (snake_case, sagt was sie tut) wählst du. Vergeben sind "
                        f"schon: {', '.join(f['name'] for f in vorhanden[-80:]) or 'keine'}.\n\nAufbau:\n{VORLAGE}\n{REGELN}",
                        {"skills/__init__.py": ""}, erlaubt)
    if erg:
        plan, code, grund = {"name": erg[0]}, erg[1], erg[2]
    else:
        plan, code, grund = code_anfragen(
            f"{kopf}Vorhandene Fähigkeiten (nicht doppeln – passt eine schon fast, nenne ihren Namen in \"verbessern\" "
            f"statt neu zu schreiben, der Quelltext-Block entfällt dann):\n{liste}\n\nAufbau:\n{VORLAGE}\n{REGELN}", True)
    ziel = str(plan.get("verbessern") or "").strip()
    if ziel and not daten.get("_umgeleitet") and re.fullmatch(r"[a-z][a-z0-9_]{1,40}", ziel) \
            and (SKILLS / f"{ziel}.py").is_file():
        lernen({**daten, "verbessern": ziel, "_umgeleitet": True})
        return
    name = str(plan.get("name") or "")
    if grund:
        ablehnen(name, beschreibung, auftrag, grund)
        return
    if (gleich := doppelt(name, code, vorhanden)):
        lifespace.events.publish("faehigkeit.abgelehnt", {
            "name": name, "auftrag": auftrag, "beschreibung": beschreibung,
            "grund": f"fast gleich wie die vorhandene Fähigkeit {gleich} – nutze sie oder verbessere sie "
                     f"(faehigkeit_lernen mit verbessern: {gleich})"})
        kg.zaehle("faehigkeiten", "doppelt")
        return
    einreichen(name, code, beschreibung, f"Fähigkeit {name}: {beschreibung}", auftrag=auftrag)


def einreichen(name: str, code: str, beschreibung: str, aenderung: str, herkunft: str = "", auftrag: str = "",
               ersetzen: bool = False) -> bool:
    """Neue (oder mit ``ersetzen`` verbesserte) Fähigkeit über die Selbstoptimierung (Test, Messwert, ggf.
    Freigabe) übernehmen."""
    kennung = {"auftrag": auftrag} if auftrag else {}
    if not re.fullmatch(r"[a-z][a-z0-9_]{1,40}", name) or (SKILLS / f"{name}.py").exists() != ersetzen:
        lifespace.events.publish("faehigkeit.abgelehnt", {"name": name, "beschreibung": beschreibung, **kennung,
                                                          "grund": "ungültiger oder schon vergebener Name"})
        return False
    try:
        ast.parse(code)
    except SyntaxError as exc:
        lifespace.events.publish("faehigkeit.abgelehnt", {"name": name, **kennung, "grund": f"Syntaxfehler: {exc.msg}"})
        return False
    erg = lifespace.self.propose_change({f"skills/{name}.py": code}, beschreibung=aenderung)
    if erg["status"].startswith("angenommen"):
        verzeichnis()
        if ersetzen:
            lifespace.memory.set(f"bilanz:{name}", {})      # die verbesserte Fassung beginnt ohne Fehlerbilanz
        lifespace.events.publish("faehigkeit.gelernt", {"name": name, "beschreibung": beschreibung, **kennung,
                                                        **({"verbessert": True} if ersetzen else {}),
                                                        **({"herkunft": herkunft} if herkunft else {})})
        kg.zaehle("faehigkeiten", "uebernommen" if herkunft else ("verbessert" if ersetzen else "gelernt"))
        return True
    lifespace.events.publish("faehigkeit.abgelehnt", {"name": name, **kennung, "grund": erg.get("grund")})
    kg.zaehle("faehigkeiten", "abgelehnt")
    return False


CODE_MAX = 64 * 1024


def uebernehmen(daten: dict):
    """Fähigkeit eines anderen Geistes (Verbund) – wird geprüft wie eine selbst gelernte."""
    name, code = str(daten.get("name") or ""), str(daten.get("code") or "")
    herkunft = str(daten.get("herkunft") or "anderer Geist")[:40]
    beschreibung = str(daten.get("beschreibung") or "")[:300]
    if not code.strip() or len(code) > CODE_MAX:
        lifespace.events.publish("faehigkeit.abgelehnt", {"name": name, "grund": "kein oder zu großer Quelltext"})
        return
    if einreichen(name, code, beschreibung, f"Fähigkeit {name} von {herkunft} übernommen: {beschreibung}", herkunft):
        kg.merke(f"Fähigkeit {name} von {herkunft} übernommen: {beschreibung}", typ="lernen", quelle=herkunft,
                 wichtigkeit=6)


def main():
    verzeichnis()
    daten_von = lambda ev: ev.get("data") if isinstance(ev.get("data"), dict) else {}  # noqa: E731
    lernauftraege: queue.Queue = queue.Queue()
    lifespace.events.subscribe("faehigkeit.ausfuehren", lambda ev: auftraege.put(daten_von(ev)))
    lifespace.events.subscribe("faehigkeit.lernen", lambda ev: lernauftraege.put(daten_von(ev)))
    lifespace.events.subscribe("faehigkeit.uebernehmen", lambda ev: lernauftraege.put({**daten_von(ev), "_uebernahme": True}))

    def arbeite(q: queue.Queue, fn, art: str):
        while True:
            daten = q.get()
            try:
                fn(daten)
            except Exception as exc:  # noqa: BLE001 – ein Auftrag darf die Fähigkeiten nicht beenden
                print(f"Fehler bei {art}: {exc}", flush=True)

    # Lernen (Selbstoptimierung mit Test und ggf. Freigabe, Minuten) blockiert das Ausführen nicht
    threading.Thread(target=arbeite, args=(lernauftraege, lambda d: uebernehmen(d) if d.get("_uebernahme") else lernen(d),
                                           "lernen"), daemon=True).start()
    print(f"Fähigkeiten bereit: {[f['name'] for f in kg.selbst('faehigkeiten', [])]}", flush=True)
    arbeite(auftraege, ausfuehren, "ausfuehren")


if __name__ == "__main__":
    main()
