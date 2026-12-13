"""Fähigkeiten – prozedurales Gedächtnis (Voyager-Fähigkeitenbibliothek, Agent Skills).

Dienst, der dauerhaft läuft:
* ``faehigkeit.ausfuehren`` {name, argumente} → ``faehigkeit.ergebnis``
* ``faehigkeit.lernen`` {beschreibung} → das LLM schreibt eine Fähigkeit samt Test; übernommen
  wird sie nur über ``propose_change``: der Controller prüft mit test.py (gesperrt), ob die Zahl
  bestandener Fähigkeiten steigt. Ergebnis: ``faehigkeit.gelernt`` bzw. ``faehigkeit.abgelehnt``.
Die Liste der Fähigkeiten steht für andere Module unter ``selbst:faehigkeiten``.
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
    if not re.fullmatch(r"[a-z][a-z0-9_]{1,40}", name) or (SKILLS / f"{name}.py").exists():
        lifespace.events.publish("faehigkeit.abgelehnt", {"beschreibung": beschreibung, "grund": "ungültiger Name"})
        return
    try:
        ast.parse(code)
    except SyntaxError as exc:
        lifespace.events.publish("faehigkeit.abgelehnt", {"name": name, "grund": f"Syntaxfehler: {exc.msg}"})
        return
    erg = lifespace.self.propose_change({f"skills/{name}.py": code}, beschreibung=f"Fähigkeit {name}: {beschreibung}")
    if erg["status"].startswith("angenommen"):
        verzeichnis()
        lifespace.events.publish("faehigkeit.gelernt", {"name": name, "beschreibung": beschreibung})
        kg.zaehle("faehigkeiten", "gelernt")
    else:
        lifespace.events.publish("faehigkeit.abgelehnt", {"name": name, "grund": erg.get("grund")})
        kg.zaehle("faehigkeiten", "abgelehnt")


def main():
    verzeichnis()
    daten_von = lambda ev: ev.get("data") if isinstance(ev.get("data"), dict) else {}  # noqa: E731
    lernauftraege: queue.Queue = queue.Queue()
    lifespace.events.subscribe("faehigkeit.ausfuehren", lambda ev: auftraege.put(daten_von(ev)))
    lifespace.events.subscribe("faehigkeit.lernen", lambda ev: lernauftraege.put(daten_von(ev)))

    def arbeite(q: queue.Queue, fn, art: str):
        while True:
            daten = q.get()
            try:
                fn(daten)
            except Exception as exc:  # noqa: BLE001 – ein Auftrag darf die Fähigkeiten nicht beenden
                print(f"Fehler bei {art}: {exc}", flush=True)

    # Lernen (Selbstoptimierung mit Test und ggf. Freigabe, Minuten) blockiert das Ausführen nicht
    threading.Thread(target=arbeite, args=(lernauftraege, lernen, "lernen"), daemon=True).start()
    print(f"Fähigkeiten bereit: {[f['name'] for f in kg.selbst('faehigkeiten', [])]}", flush=True)
    arbeite(auftraege, ausfuehren, "ausfuehren")


if __name__ == "__main__":
    main()
