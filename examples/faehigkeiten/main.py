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

Lernaufträge stehen dauerhaft unter ``lernauftrag:<id>`` (geteilt): Ein Neustart oder ein erschöpftes LLM-Kontingent bricht
sie nicht ab, sie gehen danach weiter – das wichtigste Ziel zuerst (Prioritätenliste). Bis 0.11.81 standen sie nur im
Arbeitsspeicher, und jeder Token-Mangel endete als „abgelehnt“.

Kaputte Fähigkeiten werden abgeschaltet: nach ``FEHLER_MAX`` Fehlern bzw. ``LEER_MAX`` leeren Ergebnissen
in Folge schaltet der Controller sie über ``lifespace.self.retire`` ab (gesichert, nach ``abgeschaltet/``
verschoben, in der Liste der Selbständerungen sichtbar und zurücknehmbar) – live liefen Ziele sonst Schritt
um Schritt gegen dieselbe defekte Fähigkeit. Ein brauchbares Ergebnis setzt die Zähler zurück.
"""

import ast
import difflib
import importlib.util
import inspect
import queue
import re
import threading
import time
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
LERNEN_OFFEN_MAX = 30       # mehr wartende Lernaufträge nimmt der Dienst nicht an
NEUSTARTS_MAX = 3           # so oft darf ein Auftrag mitten in der Arbeit abreißen (Neustart), dann gilt er als abgelehnt
ARCHIV_NACH_S = 3 * 86400   # Erledigtes wandert danach ins Archiv
PAUSE_LLM_S = 300           # so lange ruht ein Auftrag, dem das LLM fehlte


class LLMFehlt(Exception):
    """Dem Auftrag fehlt nur das LLM: er wartet, statt zu scheitern."""


def laden(name: str):
    pfad = SKILLS / f"{name}.py"
    if not re.fullmatch(r"[a-z][a-z0-9_]{1,40}", name or "") or not pfad.is_file():
        raise ValueError(f"Fähigkeit {name!r} gibt es nicht")
    spec = importlib.util.spec_from_file_location(f"skill_{name}", pfad)
    modul = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(modul)
    return modul


def aufruf(modul) -> str:
    """Argumente von ausfuehren() – ohne sie rät der Geist sie (live die häufigste Ursache für „3 Fehler in Folge“)."""
    try:
        return str(inspect.signature(modul.ausfuehren))[:200]
    except (AttributeError, TypeError, ValueError):
        return ""


def verzeichnis() -> list[dict]:
    out = []
    for p in sorted(SKILLS.glob("*.py")):
        if p.name.startswith("_"):
            continue
        try:
            beschreibung = laden(p.stem).BESCHREIBUNG
        except (Exception, KeyboardInterrupt):  # noqa: BLE001 – eine kaputte Fähigkeit (live: numpy-Import brach mit
            continue                           # SIGINT ab) darf nicht alle anderen mitreißen
        out.append({"name": p.stem, "beschreibung": str(beschreibung)[:200], "aufruf": aufruf(laden(p.stem))})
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

    if not (SKILLS / f"{name}.py").is_file():
        aehnlich = difflib.get_close_matches(name, [p.stem for p in SKILLS.glob("*.py") if not p.name.startswith("_")], 5, 0.4)
        lifespace.events.publish("faehigkeit.ergebnis", {"name": name, "auftrag": daten.get("auftrag"), "fehler":
                                                         f"Eine Fähigkeit {name!r} gibt es nicht. Ähnlich: {', '.join(aehnlich) or 'keine'}"})
        return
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
          "mindestens zwei aussagekräftigen assert, und ebenso ohne Gedächtnis, Ereignisse, Lautsprecher, Mikrofon und Kamera (bei der "
          "Übernahme sind sie nicht da); Dateien nur in einem eigenen tempfile-Ordner. ausfuehren() darf höchstens "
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


def asserts(code: str) -> int:
    """Aussagekräftige assert im test() – gezählt wie in test.py."""
    try:
        test_fn = next((n for n in ast.parse(code).body if isinstance(n, ast.FunctionDef) and n.name == "test"), None)
    except SyntaxError:
        return 0
    return sum(isinstance(n, ast.Assert) and not isinstance(n.test, ast.Constant) for n in ast.walk(test_fn)) if test_fn else 0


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
        if not zeile.startswith("OK "):
            return f"test.py meldet: {zeile or 'nichts zu dieser Fähigkeit'}"
        # Hier schon verlangen, was die Übernahme verlangt: Live fiel ein Drittel aller fertigen Arbeiten erst dort durch
        if pfad in dateien and (neu := asserts(code)) <= (alt := asserts(dateien[pfad])):
            return f"test() hat {neu} assert, die bisherige Fassung {alt}. Behalte die alten und prüfe das neue Verhalten mit mindestens {alt - neu + 1} weiteren."
        return ""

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


def melden(topic: str, daten: dict):
    """Ergebnis eines Auftrags: dauerhaft am Lernauftrag und als Ereignis."""
    key = f"lernauftrag:{daten.get('auftrag')}"
    a = lifespace.memory.get(key, None, geteilt=True) if daten.get("auftrag") else None
    if isinstance(a, dict):
        gelernt = topic == "faehigkeit.gelernt"
        text = (f"Fähigkeit {daten.get('name')} {'verbessert' if daten.get('verbessert') else 'gelernt'} und geprüft – jetzt mit "
                f"faehigkeit {{\"name\": \"{daten.get('name')}\"}} ausführen" if gelernt
                else f"Fehler: Lernen abgelehnt ({str(daten.get('grund') or 'ohne Grund')[:400]})")
        a.pop("wartet", None)
        a.update({"status": "gelernt" if gelernt else "abgelehnt", "ergebnis": text, "name": daten.get("name"), "erledigt": kg.jetzt()})
        lifespace.memory.set(key, a, geteilt=True)
    lifespace.events.publish(topic, daten)


def ablehnen(name: str, beschreibung: str, auftrag: str, grund: str):
    if grund.startswith("LLM nicht verfügbar"):
        raise LLMFehlt(grund)
    melden("faehigkeit.abgelehnt", {"name": name, "beschreibung": beschreibung, "grund": grund,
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
        melden("faehigkeit.abgelehnt", {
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
        melden("faehigkeit.abgelehnt", {"name": name, "beschreibung": beschreibung, **kennung,
                                        "grund": "ungültiger oder schon vergebener Name"})
        return False
    try:
        ast.parse(code)
    except SyntaxError as exc:
        melden("faehigkeit.abgelehnt", {"name": name, **kennung, "grund": f"Syntaxfehler: {exc.msg}"})
        return False
    erg = lifespace.self.propose_change({f"skills/{name}.py": code}, beschreibung=aenderung)
    if erg["status"].startswith("angenommen"):
        verzeichnis()
        if ersetzen:
            lifespace.memory.set(f"bilanz:{name}", {})      # die verbesserte Fassung beginnt ohne Fehlerbilanz
        melden("faehigkeit.gelernt", {"name": name, "beschreibung": beschreibung, **kennung,
                                      **({"verbessert": True} if ersetzen else {}), **({"herkunft": herkunft} if herkunft else {})})
        kg.zaehle("faehigkeiten", "uebernommen" if herkunft else ("verbessert" if ersetzen else "gelernt"))
        return True
    grund = str(erg.get("grund") or "")
    zeile = next((z for z in str(erg.get("test_ausgabe") or "").splitlines() if z.startswith(f"NEIN {name}:")), "")
    if zeile:                                    # „Messwert nicht besser“ allein sagt nicht, dass ihr eigener Test durchfiel
        grund = f"Der Test besteht bei der Übernahme nicht: {zeile[:400]}"
    melden("faehigkeit.abgelehnt", {"name": name, **kennung, "grund": grund})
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


# --------------------------------------------------------------------------- Dauerhafte Lernaufträge
neues = threading.Event()               # ein Auftrag ist dazugekommen


def lernauftraege() -> list[dict]:
    return [{"key": k, **a} for k, a in lifespace.memory.eintraege("lernauftrag:", geteilt=True) if isinstance(a, dict)]


def annehmen(daten: dict):
    """Auftrag festhalten – der Geist legt seinen selbst an, andere Skripte schicken nur das Ereignis."""
    text = str(daten.get("beschreibung") or "").strip()[:800]
    auftrag = str(daten.get("auftrag") or "")[:40] or kg.neue_id()
    key = f"lernauftrag:{auftrag}"
    if not text:
        return
    if sum(a.get("status") in ("offen", "in_arbeit") for a in lernauftraege()) > LERNEN_OFFEN_MAX:
        ablehnen("", text, auftrag, f"es warten schon {LERNEN_OFFEN_MAX} Lernaufträge")
        return
    if not isinstance(lifespace.memory.get(key, None, geteilt=True), dict):
        lifespace.memory.set(key, {"text": text, "verbessern": str(daten.get("verbessern") or "")[:41], "status": "offen",
                                   "quelle": str(daten.get("quelle") or "skript")[:40], "erstellt": kg.jetzt()}, geteilt=True)
    neues.set()


def naechster() -> dict | None:
    """Der wichtigste Auftrag, der jetzt weitergehen kann (Reihenfolge der Prioritätenliste, sonst der älteste)."""
    liste = {a.get("key"): a for a in kg.aufgaben()}
    bereit = [a for a in lernauftraege() if a.get("status") in ("offen", "in_arbeit") and isinstance(a.get("text"), str)
              and kg.warten_vorbei(a) and not (liste.get(a["key"]) or {}).get("pausiert")]
    zahl = lambda v: v if isinstance(v, (int, float)) else 0        # noqa: E731 – fremdbeschreibbar
    return min(bereit, key=lambda a: (-zahl((liste.get(a["key"]) or {}).get("gewicht")), zahl(a.get("erstellt"))), default=None)


def bearbeiten(a: dict):
    key, auftrag = a["key"], a["key"].split(":", 1)[1]
    wert = {k: v for k, v in a.items() if k not in ("key", "wartet")}
    lifespace.memory.set(key, {**wert, "status": "in_arbeit", "zuletzt": kg.jetzt()}, geteilt=True)
    try:
        with lifespace.llm.aufgabe(key):
            lernen({"beschreibung": wert["text"], "verbessern": wert.get("verbessern"), "auftrag": auftrag})
    except LLMFehlt as exc:
        lifespace.memory.set(key, {**wert, "status": "offen", "zuletzt": kg.jetzt(), "ergebnis": f"wartet auf das LLM ({str(exc)[:160]})",
                                   "wartet": kg.warten_auf_llm(PAUSE_LLM_S, str(exc))}, geteilt=True)
        print(f"Lernauftrag {auftrag} wartet auf das LLM", flush=True)
        return
    except Exception as exc:  # noqa: BLE001 – ein Auftrag darf den Dienst nicht beenden, und er soll nicht ewig wiederkehren
        print(f"Fehler bei lernen: {exc}", flush=True)
        melden("faehigkeit.abgelehnt", {"name": "", "beschreibung": wert["text"], "auftrag": auftrag, "grund": f"{type(exc).__name__}: {exc}"[:300]})
        return
    stand = lifespace.memory.get(key, {}, geteilt=True)
    if isinstance(stand, dict) and stand.get("status") == "in_arbeit":           # ohne Meldung zurückgekehrt
        melden("faehigkeit.abgelehnt", {"name": "", "beschreibung": wert["text"], "auftrag": auftrag, "grund": "ohne Ergebnis beendet"})


def nach_neustart():
    """Was mitten in der Arbeit abriss, beginnt von vorn; Erledigtes ins Archiv."""
    for a in lernauftraege():
        key = a.pop("key")
        if a.get("status") == "in_arbeit":
            a["neustarts"] = (a["neustarts"] if isinstance(a.get("neustarts"), int) else 0) + 1
            if a["neustarts"] > NEUSTARTS_MAX:
                melden("faehigkeit.abgelehnt", {"name": "", "beschreibung": a.get("text"), "auftrag": key.split(":", 1)[1],
                                                "grund": f"{NEUSTARTS_MAX}-mal mitten in der Arbeit abgerissen"})
            else:
                lifespace.memory.set(key, {**a, "status": "offen"}, geteilt=True)
        elif a.get("status") in ("gelernt", "abgelehnt") and isinstance(a.get("erledigt"), (int, float)) \
                and kg.jetzt() - a["erledigt"] > ARCHIV_NACH_S:
            lifespace.memory.set(f"archiv:{key}", a, geteilt=True)
            lifespace.memory.delete(key, geteilt=True)


def lerndienst(uebernahmen: queue.Queue):
    while True:
        try:
            while not uebernahmen.empty():
                uebernehmen(uebernahmen.get())
            neues.clear()
            if (a := naechster()):
                bearbeiten(a)
            else:
                neues.wait(60)
        except Exception as exc:  # noqa: BLE001
            print(f"Fehler bei lernen: {exc}", flush=True)
            time.sleep(5)


def main():
    verzeichnis()
    daten_von = lambda ev: ev.get("data") if isinstance(ev.get("data"), dict) else {}  # noqa: E731
    uebernahmen: queue.Queue = queue.Queue()
    nach_neustart()
    lifespace.events.subscribe("faehigkeit.ausfuehren", lambda ev: auftraege.put(daten_von(ev)))
    lifespace.events.subscribe("faehigkeit.lernen", lambda ev: annehmen(daten_von(ev)))
    lifespace.events.subscribe("faehigkeit.uebernehmen", lambda ev: (uebernahmen.put(daten_von(ev)), neues.set()))

    def arbeite(q: queue.Queue, fn, art: str):
        while True:
            daten = q.get()
            try:
                fn(daten)
            except Exception as exc:  # noqa: BLE001 – ein Auftrag darf die Fähigkeiten nicht beenden
                print(f"Fehler bei {art}: {exc}", flush=True)

    # Lernen (Selbstoptimierung mit Test und ggf. Freigabe, Minuten) blockiert das Ausführen nicht
    threading.Thread(target=lerndienst, args=(uebernahmen,), daemon=True).start()
    print(f"Fähigkeiten bereit: {[f['name'] for f in kg.selbst('faehigkeiten', [])]}", flush=True)
    arbeite(auftraege, ausfuehren, "ausfuehren")


if __name__ == "__main__":
    main()
