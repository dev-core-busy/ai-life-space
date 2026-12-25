"""Programmieren in vielen kleinen Schritten: Das LLM gibt Shell-Befehle, sieht deren Ausgabe und berichtigt sich, bis die
Aufgabe erledigt UND geprüft ist – statt ein ganzes Programm blind in einer einzigen Antwort zu schreiben.

    erg = lifespace.programmierer.arbeite("Schreibe …", {"test.py": test}, abgabe=["skills/*.py"],
                                          pruefbefehl="python test.py", pruefen=lambda dateien, ausgabe, w: "")
    if erg["status"] == "fertig": erg["dateien"]

Der Ablauf (ein Werkzeug ``bash``, jede Aktion in einer frischen Shell, Abgabe über ein Zeichen in der Ausgabe, Rückmeldung bei
Formatfehlern, Kürzen langer Ausgaben) ist von mini-swe-agent übernommen: MIT License, Copyright (c) 2025 Kilian A. Lieret and
Carlos E. Jimenez, siehe ``docs/lizenzen/mini-swe-agent.txt``. Geändert: Ausführung in der Werkstatt des Controllers, das eine
LLM des Controllers, und eine Abgabe gilt erst, wenn die Prüfung außerhalb des Modells bestanden ist.
"""

from __future__ import annotations

import ast
import re
import time
from pathlib import Path
from typing import Callable

from . import llm
from .client import LifespaceError
from .protocol import RATE_LIMITED
from .werkstatt import Werkstatt

ABGABE = "AUFGABE_FERTIG_ZUR_PRUEFUNG"
SCHRITTE, MINUTEN, TOKENS = 30, 10, 120_000
ANTWORT_TOKENS = 12_000
WARTEN_S, WARTE_TAKT_S = 1500, 15     # so lange auf neues LLM-Kontingent warten, Abstand der Versuche
MAHNEN = 0.65                         # ab diesem Anteil von Budget oder Schritten zum Abschluss drängen
FORMATFEHLER_MAX = 3                  # in Folge – dann kann dieses LLM keine Werkzeugaufrufe
ABLEHNUNGEN_MAX = 5
KONTEXT_ZEICHEN = 32_000              # darüber werden alte Ausgaben und alte Befehle eingekürzt
BEHALTEN = 10                         # so viele der letzten Nachrichten bleiben dabei ungekürzt
ALT_ZEICHEN = 500

BASH = {"name": "bash", "description": "Führt einen Shell-Befehl im Arbeitsordner aus und liefert Ausgabe und Exit-Code.",
        "parameters": {"type": "object", "required": ["befehl"], "properties": {
            "befehl": {"type": "string", "description": "Der Befehl (mehrzeilig erlaubt)"}}}}

SYSTEM = f"""Du bist ein erfahrener Python-Programmierer und arbeitest selbständig in einer Linux-Shell.
Jede deiner Antworten enthält genau einen Aufruf des Werkzeugs bash, davor höchstens ein Satz, was du vorhast.

Arbeitsweise:
1. Beginne mit der Datei selbst. Nachsehen nur, was du wirklich brauchst: Benutzt dein Programm lifespace, steht jede Funktion
   in /opt/lifespace-sdk/lifespace/<modul>.py (gezielt mit grep -n -A8 "^def ") – nicht raten.
2. Schreibe eine neue Datei mit cat <<'EOF' > datei … EOF. Ist danach nur eine Stelle falsch, schreibe NICHT die ganze Datei neu,
   sondern ersetze genau diese Stelle:
   python - <<'EOF'
   p = "datei.py"; s = open(p).read(); alt = '''…'''; neu = '''…'''; assert s.count(alt) == 1; open(p, "w").write(s.replace(alt, neu))
   EOF
3. Läuft nach einer Änderung eine automatische Prüfung, steht ihr Ergebnis gleich dabei – nicht noch einmal selbst starten.
   Führe dein Programm mit echten Beispielen aus, auch mit leeren und ungewöhnlichen Eingaben; schreiben und ausführen geht in
   einem Befehl. Suche bei einem Fehler erst die Ursache. Scheitert derselbe Fehler zweimal, wähle einen einfacheren Aufbau.
   Was richtig ist, sagt der Auftrag, nicht die Ausgabe deines Programms: Widersprechen sich beide, ist der Code falsch. Passe
   nie einen Test an, nur damit er besteht. Gib jedem assert den tatsächlichen Wert mit (assert erg == 4, erg). Geh vor der Abgabe jede Angabe des Auftrags mit einem Beispiel durch.
4. Räume Hilfsdateien weg und gib ab mit genau diesem Befehl, allein und ohne weitere Befehle: echo {ABGABE}

Regeln der Umgebung: Jeder Befehl läuft in einer neuen Shell im Arbeitsordner; cd und Variablen gelten nur für ihn. Nach 60
Sekunden wird er abgebrochen, also nichts Interaktives. Es gibt kein direktes Netz und kein pip: ins Internet, zum LLM und zu
Paketen geht es nur über das Python-Paket lifespace. Was nach außen wirkt (Ereignisse, Sprechen, Gedächtnis schreiben), ist
hier nur Trockenlauf und wird nach der Ausgabe gemeldet."""


def uebersicht(module: tuple[str, ...]) -> str:
    """Aufrufe des SDK mit je einer Zeile Erklärung, aus dem Quelltext gelesen – sonst schlägt das LLM sie Schritt für Schritt
    nach (im Vergleich ein Drittel aller Schritte). ``"kognition:merke,erinnere"`` nimmt nur die genannten Funktionen."""
    zeilen = []
    for angabe in module:
        name, _, nur = angabe.partition(":")
        for f in ast.parse((Path(__file__).parent / f"{name}.py").read_text()).body:
            if not isinstance(f, ast.FunctionDef) or f.name.startswith("_") or (nur and f.name not in nur.split(",")):
                continue
            doku = " ".join((ast.get_docstring(f) or "").split("\n\n")[0].split())
            ergebnis = f" -> {ast.unparse(f.returns)}" if f.returns else ""
            zeilen.append(f"lifespace.{name}.{f.name}({ast.unparse(f.args)}){ergebnis}" + (f"  # {doku[:170]}" if doku else ""))
    return "\n".join(zeilen)


def abgerissen(befehl: str) -> bool:
    """Textblock (``<<'EOF'``) ohne Abschluss: Der Befehl kam unvollständig an. Ausgeführt schriebe er eine halbe Datei – live
    achtmal hintereinander, das Modell suchte den Fehler bei sich."""
    return any(not re.search(rf"^\t*{re.escape(m[2])}[ \t]*$", befehl[m.end():], re.M)
               for m in re.finditer(r"(?<!<)<<-?\s*(['\"]?)([A-Za-z_]\w*)\1", befehl))


def _laenge(n: dict) -> int:
    return len(str(n.get("content") or "")) + sum(len(str(a.get("arguments"))) for a in n.get("tool_calls") or [])


def _kurz(text: str) -> str:
    return text if len(text) <= ALT_ZEICHEN else f"{text[:ALT_ZEICHEN]} [… gekürzt, bei Bedarf neu ansehen]"


def eindampfen(verlauf: list[dict]) -> list[dict]:
    """Zu langer Verlauf: alte Ausgaben und alte Befehle kürzen. Auftrag und die letzten Nachrichten bleiben ganz, und
    jede Ausgabe bleibt bei ihrem Aufruf."""
    if sum(map(_laenge, verlauf)) <= KONTEXT_ZEICHEN:
        return verlauf
    out = []
    for i, n in enumerate(verlauf):
        if i >= 2 and i < len(verlauf) - BEHALTEN:
            n = {**n, "content": _kurz(str(n.get("content") or ""))}
            if n.get("tool_calls"):
                n["tool_calls"] = [{**a, "arguments": {k: _kurz(str(v)) for k, v in (a.get("arguments") or {}).items()}}
                                   for a in n["tool_calls"]]
        out.append(n)
    return out


# Ganze Datei neu geschrieben: „cat <<'EOF' > datei“ oder „cat > datei <<'EOF'“ (nie „>>“)
_GANZE_DATEI = re.compile(r"cat[ \t]+(?:<<-?[ \t]*(['\"]?)(\w+)\1[ \t]*>(?!>)[ \t]*(\S+)|>(?!>)[ \t]*(\S+)[ \t]*<<-?[ \t]*(['\"]?)(\w+)\5)[^\n]*\n(.*?)^\t*(?:\2|\6)[ \t]*$",
                          re.S | re.M)
UEBERHOLT = "[frühere Fassung – später vollständig neu geschrieben]"


def _pfad(p: str) -> str:
    return p.strip("'\"").removeprefix("./")


def ueberholtes(verlauf: list[dict], dateien: dict[str, str] | None = None) -> list[dict]:
    """Fassungen einer Datei, die später ganz neu geschrieben wurde, nicht weiter mitschicken. Jeder Schritt schickt den ganzen Verlauf;
    die gültige Fassung bleibt vollständig (gekürzt man sie, halbierte sich im Versuch die Erfolgsquote). ``dateien``: stehen am
    Anfang auch im Auftrag."""
    antworten = {n.get("tool_call_id"): str(n.get("content") or "") for n in verlauf if n.get("role") == "tool"}
    spaeter: set[str] = set()
    out = list(verlauf)
    for i in range(len(verlauf) - 1, 1, -1):
        aufrufe = []
        for a in reversed(verlauf[i].get("tool_calls") or []):
            befehl = (a.get("arguments") or {}).get("befehl") if isinstance(a.get("arguments"), dict) else None
            if isinstance(befehl, str) and not antworten.get(str(a.get("id") or ""), "Nicht ausgeführt").startswith("Nicht ausgeführt"):
                hier = set()
                for m in reversed(list(_GANZE_DATEI.finditer(befehl))):
                    datei = _pfad(m[3] or m[4])
                    if datei in spaeter | hier and len(m[7]) > len(UEBERHOLT):
                        befehl = befehl[:m.start(7)] + UEBERHOLT + "\n" + befehl[m.end(7):]
                    hier.add(datei)
                spaeter |= hier
                if befehl != a["arguments"]["befehl"]:
                    a = {**a, "arguments": {**a["arguments"], "befehl": befehl}}
            aufrufe.insert(0, a)
        if aufrufe:
            out[i] = {**verlauf[i], "tool_calls": aufrufe}
    if len(out) > 1:
        auftrag = str(out[1].get("content") or "")
        for pfad, text in (dateien or {}).items():
            if _pfad(pfad) in spaeter and len(text) > len(UEBERHOLT) and text in auftrag:
                auftrag = auftrag.replace(text, UEBERHOLT)
        out[1] = {**out[1], "content": auftrag}
    return out


def _ausgabe(erg: dict) -> str:
    kopf = "Zeit abgelaufen – der Befehl wurde abgebrochen" if erg.get("zeit_abgelaufen") else f"Exit-Code {erg.get('exit')}"
    teile = [kopf, str(erg.get("ausgabe") or "").rstrip() or "(keine Ausgabe)"]
    if erg.get("trockenlauf"):
        teile.append("Trockenlauf – das hätte nach außen gewirkt:\n" + "\n".join(f"- {t}" for t in erg["trockenlauf"]))
    return "\n".join(teile)


def _abgegeben(erg: dict) -> bool:
    zeilen = str(erg.get("ausgabe") or "").strip().splitlines()
    return erg.get("exit") == 0 and bool(zeilen) and zeilen[-1].strip() == ABGABE


def arbeite(auftrag: str, dateien: dict[str, str] | None = None, *, abgabe: list[str], pruefbefehl: str = "",
            pruefen: Callable[[dict, str, Werkstatt], str] | None = None, fest: dict[str, str] | None = None,
            laufend_pruefen: bool = False, schritte: int = SCHRITTE, minuten: float = MINUTEN, tokens: int = TOKENS, warten_s: float = WARTEN_S, sdk: tuple[str, ...] = (),
            denken: bool | None = None) -> dict:
    """Arbeitet ``auftrag`` ab und liefert ``{"status", "grund", "dateien", "schritte", "tokens", "gewartet_s", "dauer_s"}``.

    ``sdk``: Module, deren Aufrufe gleich mitgegeben werden (``uebersicht``).

    ``dateien`` liegen am Anfang im Arbeitsordner, ``abgabe`` sind die Pfade (``*`` erlaubt), die zurückkommen.
    Geprüft wird nach der Abgabe: ``fest`` (Prüfdateien) wird wiederhergestellt, ``pruefbefehl`` muss mit 0 enden und
    ``pruefen(dateien, ausgabe, werkstatt)`` darf nichts beanstanden; sonst geht die Beanstandung zurück an das LLM. Mit ``laufend_pruefen``
    läuft dieselbe Prüfung nach jeder Änderung der abzugebenden Dateien von selbst – das spart dem LLM viele Schritte
    (nur für Prüfungen, die Sekunden dauern).

    Ist das LLM-Kontingent der Stunde erschöpft, wartet der Auftrag bis zu ``warten_s`` und macht dann an derselben Stelle weiter
    (der Controller lässt andere Hintergrundarbeit solange zurückstehen); die Wartezeit zählt nicht zu ``minuten``.

    Status: ``fertig`` (geprüft) · ``grenze`` (Schritte, Zeit, Tokens oder Ablehnungen verbraucht) · ``ohne_werkzeuge``
    (das LLM liefert keine Befehle) · ``llm`` (nicht verfügbar) · ``werkstatt`` (keine frei). Wirft nie ``LifespaceError``."""
    start, verbraucht, n, letzte, gewartet = time.time(), 0, 0, "", 0.0

    def ende(status: str, grund: str = "", erg: dict | None = None) -> dict:
        return {"status": status, "grund": grund[:600], "dateien": erg or {}, "schritte": n, "tokens": verbraucht,
                "gewartet_s": round(gewartet), "dauer_s": round(time.time() - start, 1)}

    try:
        raum = Werkstatt({**(dateien or {}), **(fest or {})})
    except LifespaceError as exc:
        return ende("werkstatt", exc.message)
    vorhanden = ", ".join(sorted({**(dateien or {}), **(fest or {})})) or "keine"
    verlauf = [{"role": "system", "content": SYSTEM},
               {"role": "user", "content": f"{auftrag}\n\nVorhandene Dateien: {vorhanden}\nAbgegeben wird: {', '.join(abgabe)}"
                + (f"\nGeprüft wird danach mit: {pruefbefehl}" if pruefbefehl else "")
                + (f"\n\nAufrufe des Pakets lifespace (import lifespace), vollständig – nicht noch einmal nachschlagen:\n{uebersicht(sdk)}"
                   if sdk else "")}]

    def beanstandung() -> tuple[str, dict]:
        ausgabe = ""
        if pruefbefehl:
            erg = raum.ausfuehren(pruefbefehl, 120, dateien=fest)
            ausgabe = str(erg.get("ausgabe") or "")
            if erg.get("exit") != 0:
                return f"Der Prüfbefehl ist gescheitert.\n{_ausgabe(erg)}", {}
        fertige = raum.lesen(abgabe)
        if not fertige:
            return f"Keine Datei gefunden, die zu {', '.join(abgabe)} passt.", {}
        return (str(pruefen(fertige, ausgabe, raum) or "") if pruefen else ""), fertige

    formatfehler = ablehnungen = 0
    gemahnt = False
    ausgeufert = False                       # die letzte Antwort war nur Nachdenken bis ans Limit
    try:
        anfang = zuletzt = raum.lesen(abgabe)
        while True:
            schluss = (f"nach {schritte} Schritten nicht fertig" if n >= schritte else
                       f"nach {minuten:g} Minuten nicht fertig" if time.time() - start - gewartet > minuten * 60 else
                       f"Token-Budget ({tokens}) verbraucht" if verbraucht >= tokens else "")
            if schluss:                          # es entscheidet die Prüfung, nicht ob das LLM noch „fertig“ sagen konnte
                grund, fertige = beanstandung() if raum.lesen(abgabe) != anfang else (letzte or "nichts geändert", {})
                return ende("grenze", f"{schluss}. {grund}") if grund else ende("fertig", f"{schluss}, aber geprüft", fertige)
            if not gemahnt and (verbraucht > tokens * MAHNEN or n > schritte * MAHNEN):
                gemahnt = True
                verlauf.append({"role": "user", "content": "Das Budget geht zu Ende. Behebe nur noch, was falsch ist, und gib dann ab."})
            n += 1
            verlauf = eindampfen(ueberholtes(verlauf, dateien))
            pause = time.time()
            try:
                r = llm.chat(verlauf, [BASH], max_tokens=ANTWORT_TOKENS, denken=False if ausgeufert else denken)
            except LifespaceError as exc:
                if exc.code != RATE_LIMITED or "pro day" in exc.message or gewartet >= warten_s:
                    return ende("llm", exc.message)
                time.sleep(WARTE_TAKT_S)
                gewartet += time.time() - pause
                n -= 1
                continue
            gewartet += r.get("gewartet_s") or 0.0           # in der Schlange vor dem Kontingent
            verbrauch = r.get("usage") or {}
            verbraucht += int(verbrauch.get("input_tokens") or 0) + int(verbrauch.get("output_tokens") or 0)
            aufrufe = [a for a in r.get("tool_calls") or [] if isinstance(a, dict)]
            text = str(r.get("content") or "")
            if not aufrufe:
                formatfehler += 1
                abgeschnitten = ausgeufert = r.get("stop_reason") in ("length", "max_tokens")
                if formatfehler >= FORMATFEHLER_MAX:
                    return ende(*(("grenze", "Antworten mehrfach abgeschnitten") if abgeschnitten else
                                  ("ohne_werkzeuge", "das LLM ruft das Werkzeug bash nicht auf")))
                verlauf += [{"role": "assistant", "content": text[:4000] or "(leer)"}, {"role": "user", "content": (
                    "Deine Antwort wurde abgeschnitten. Überlege kürzer und rufe bash auf; große Dateien in mehreren Teilen schreiben." if abgeschnitten else
                    "Kein Aufruf des Werkzeugs bash gefunden. Jede Antwort muss genau einen enthalten; fertig bist du erst mit "
                    f"dem Befehl: echo {ABGABE}")}]
                continue
            ausgeufert = False
            verlauf.append({"role": "assistant", "content": text, "tool_calls": aufrufe})
            for a in aufrufe:
                befehl = (a.get("arguments") or {}).get("befehl") if isinstance(a.get("arguments"), dict) else None
                if a.get("name") != "bash" or not isinstance(befehl, str) or not befehl.strip():
                    formatfehler += 1
                    antwort = "Ungültiger Aufruf: nur das Werkzeug bash mit dem Text „befehl“."
                elif abgerissen(befehl):
                    antwort = ("Nicht ausgeführt: Der Befehl kam unvollständig an, dem Textblock fehlt die Abschlusszeile. Nichts wurde "
                               "geändert. Sende ihn noch einmal vollständig, notfalls die Datei in zwei Teilen (> und >>).")
                else:
                    formatfehler = 0
                    erg = raum.ausfuehren(befehl)
                    antwort = _ausgabe(erg)
                    if _abgegeben(erg):
                        grund, fertige = beanstandung()
                        if not grund:
                            return ende("fertig", "", fertige)
                        ablehnungen += 1
                        letzte = f"Zuletzt beanstandet: {grund}"
                        antwort = f"Abgabe nicht angenommen: {grund}\nBehebe das und gib danach erneut ab."
                    elif laufend_pruefen and (stand := raum.lesen(abgabe)) != zuletzt:
                        zuletzt = stand
                        grund, _ = beanstandung()
                        antwort += "\n\nAutomatische Prüfung nach dieser Änderung: " + (
                            grund or "bestanden. Ist jede Angabe des Auftrags mit einem eigenen Beispiel geprüft, gib ab.")
                verlauf.append({"role": "tool", "tool_call_id": str(a.get("id") or ""), "content": antwort})
            if formatfehler >= FORMATFEHLER_MAX:
                return ende("ohne_werkzeuge", "das LLM ruft das Werkzeug bash nicht richtig auf")
            if ablehnungen >= ABLEHNUNGEN_MAX:
                return ende("grenze", f"{ABLEHNUNGEN_MAX} Abgaben beanstandet. {letzte}")
    except LifespaceError as exc:
        return ende("werkstatt", exc.message)
    finally:
        raum.schliessen()
