"""Fähigkeiten – prozedurales Gedächtnis (Voyager-Fähigkeitenbibliothek, Agent Skills).

Dienst, der dauerhaft läuft:
* ``faehigkeit.ausfuehren`` {name, argumente} → ``faehigkeit.ergebnis``
* ``faehigkeit.lernen`` {beschreibung} → das LLM schreibt eine Fähigkeit samt Test; übernommen
  wird sie nur über ``propose_change``: der Controller prüft mit test.py (gesperrt), ob die Zahl
  bestandener Fähigkeiten steigt. Ergebnis: ``faehigkeit.gelernt`` bzw. ``faehigkeit.abgelehnt``.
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
        except Exception:  # noqa: BLE001
            continue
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
        except Exception as exc:  # noqa: BLE001
            ergebnis["fehler"] = f"{type(exc).__name__}: {exc}"[:300]

    t = threading.Thread(target=lauf, daemon=True)
    t.start()
    t.join(15)
    if t.is_alive():
        ergebnis = {"fehler": "Zeitüberschreitung (15 s)"}
    kg.zaehle("faehigkeiten", "ausgefuehrt")
    # Nur vorhandene Fähigkeiten bewerten – ein falscher Name ist ein Fehler des Aufrufers
    if re.fullmatch(r"[a-z][a-z0-9_]{1,40}", name) and (SKILLS / f"{name}.py").is_file():
        if (grund := bilanz(name, ergebnis)) and abschalten(name, grund):
            ergebnis["abgeschaltet"] = f"Diese Fähigkeit wurde abgeschaltet ({grund}) – nicht erneut aufrufen."
    lifespace.events.publish("faehigkeit.ergebnis", {"name": name, "auftrag": daten.get("auftrag"), **ergebnis})


VORLAGE = '''BESCHREIBUNG = "…"


def ausfuehren(**argumente) -> dict:
    ...  # nur Python-Standardbibliothek, keine Netz- oder Dateizugriffe


def test():
    assert …
    assert …
'''


def lernen(daten: dict):
    beschreibung = str(daten.get("beschreibung") or "").strip()[:800]
    if not beschreibung:
        return
    vorhanden = verzeichnis()
    plan = kg.frage_json(
        f"Schreibe eine neue Fähigkeit als Python-Modul: {beschreibung}\n\n"
        f"Vorhandene Fähigkeiten (nicht doppeln): {', '.join(f['name'] for f in vorhanden)}\n\n"
        f"Aufbau:\n{VORLAGE}\nRegeln: benannte Argumente mit Standardwerten, Rückgabe als dict, "
        "test() mit mindestens zwei aussagekräftigen assert, nur Standardbibliothek. "
        '{"name": "snake_case_name", "code": "…vollständiger Modulquelltext…"}', {})
    name, code = str((plan or {}).get("name") or ""), str((plan or {}).get("code") or "")
    einreichen(name, code, beschreibung, f"Fähigkeit {name}: {beschreibung}")


def einreichen(name: str, code: str, beschreibung: str, aenderung: str, herkunft: str = "") -> bool:
    """Neue Fähigkeit über die Selbstoptimierung (Test, Messwert, ggf. Freigabe) übernehmen."""
    if not re.fullmatch(r"[a-z][a-z0-9_]{1,40}", name) or (SKILLS / f"{name}.py").exists():
        lifespace.events.publish("faehigkeit.abgelehnt", {"name": name, "beschreibung": beschreibung,
                                                          "grund": "ungültiger oder schon vergebener Name"})
        return False
    try:
        ast.parse(code)
    except SyntaxError as exc:
        lifespace.events.publish("faehigkeit.abgelehnt", {"name": name, "grund": f"Syntaxfehler: {exc.msg}"})
        return False
    erg = lifespace.self.propose_change({f"skills/{name}.py": code}, beschreibung=aenderung)
    if erg["status"].startswith("angenommen"):
        verzeichnis()
        lifespace.events.publish("faehigkeit.gelernt", {"name": name, "beschreibung": beschreibung,
                                                        **({"herkunft": herkunft} if herkunft else {})})
        kg.zaehle("faehigkeiten", "uebernommen" if herkunft else "gelernt")
        return True
    lifespace.events.publish("faehigkeit.abgelehnt", {"name": name, "grund": erg.get("grund")})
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
