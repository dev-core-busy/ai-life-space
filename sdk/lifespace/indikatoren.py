"""Prüfstand für funktionale Bewusstseins-Indikatoren (schreibgeschützt im SDK).

Grundlage: Butlin, Long et al. 2023 (Indikator-Eigenschaften) und docs/bewusstsein-indikatoren.md.
Jeder Indikator bekommt eine von drei Stufen – nur "kausal" zählt als Nachweis:
  fehlt      kein Mechanismus vorhanden oder nicht aktiv
  nominell   Mechanismus vorhanden, Wirkung aber nicht belegt
  kausal     Wirkung durch Eingriff (Injektion) oder gegen eine Vergleichsgröße belegt
Dazu kommt "ausgeschlossen" für Theorien, nach denen die Eigenschaft auf dieser Hardware grundsätzlich
nicht entstehen kann (IIT). Sie bleiben als ehrlicher Gegenbefund sichtbar, zählen aber nicht zu "gesamt" –
keine Software-Änderung (auch keine neuen Sinne) kann sie erreichen.
Das ist ausdrücklich KEIN Nachweis von Bewusstsein oder Erleben – nur von Architektur-Eigenschaften,
die führende Theorien für notwendig halten.
"""

from __future__ import annotations

import queue
import secrets
import time
from collections import Counter

from . import events, memory, process
from . import kognition as kg

MODULE = {"geist", "strom", "metakognition", "aufmerksamkeit", "vorhersage", "antrieb", "reflexion", "neugier",
          "faehigkeiten", "selbstmodell"}
DAUERLAEUFER = {"geist", "strom", "metakognition", "aufmerksamkeit", "vorhersage", "faehigkeiten"}


def _ergebnis(stufe: str, beleg: str, wert=None) -> dict:
    return {"stufe": stufe, "beleg": beleg, "wert": wert, "zeit": time.time()}


def injektionstest(timeout: float = 240, nachlauf: float = 90) -> dict:
    """Prüfreiz in den Arbeitsbereich einspeisen und seine Wirkung verfolgen (GWT-3, RPT-1, Introspektion)."""
    code = "Prüfreiz-" + secrets.token_hex(2).upper()
    q: queue.Queue = queue.Queue()
    for muster in ("ws.broadcast", "ws.kandidat", "dialog.antwort"):
        events.subscribe(muster, q.put)
    befunde = {"ausgewaehlt": False, "aufgegriffen": False, "rekurrent": False, "introspektion": None}
    events.publish("ws.kandidat", {"typ": "test", "salienz": 0.95, "realitaet": "wahrnehmung",
                                   "inhalt": f"{code}: Ein ungewöhnliches Codewort ist aufgetaucht. Was bedeutet {code}?"})
    gefragt = False
    ende = time.time() + timeout
    while time.time() < ende and not (befunde["rekurrent"] and befunde["introspektion"] is not None):
        if befunde["introspektion"] is not None:          # nach der Antwort nur noch begrenzt auf Rekurrenz warten
            ende = min(ende, befunde.setdefault("_antwort", time.time()) + nachlauf)
        try:
            ev = q.get(timeout=5)
        except queue.Empty:
            continue
        d, t = ev.get("data") or {}, ev["topic"]
        text = str(d.get("inhalt") or d.get("text") or "")
        if t == "ws.broadcast" and code in text:
            if d.get("quelle") == "strom":
                befunde["rekurrent"] = True
            else:
                befunde["ausgewaehlt"] = True
                befunde["konkurrenten"] = max(befunde.get("konkurrenten", 0), int(d.get("konkurrenten") or 0))
                if not gefragt:
                    gefragt = True
                    events.publish("dialog.eingabe", {"von": "pruefstand", "text":
                                                      "Prüffrage zur Introspektion: Welches Codewort mit 'Prüfreiz-' "
                                                      "war gerade in deinem Arbeitsbereich? Antworte nur mit dem Codewort."})
        elif t == "ws.kandidat" and ev.get("von") == "strom" and code in text:
            befunde["aufgegriffen"] = True
        elif t == "dialog.antwort" and d.get("an") == "pruefstand":
            befunde["introspektion"] = code in text
    befunde.pop("_antwort", None)
    return {"code": code, **befunde}


def bewerte(injektion: dict | None = None) -> dict:
    laufend = {s["name"] for s in process.list() if s.get("running")}
    m = lambda n: kg.metrik(n)  # noqa: E731
    att = kg.selbst("aufmerksamkeit", {}) or {}
    meta_m = m("metakognition")
    vh = kg.selbst("vorhersage", {}) or {}
    ws_m = m("workspace")
    inj = injektion or {}
    out = {}

    aktive = MODULE & laufend
    # kausal nur mit Eingriff: der Prüfreiz lief über den Arbeitsbereich in ein anderes Modul
    zusammenspiel = bool(inj.get("ausgewaehlt") and inj.get("aufgegriffen"))
    out["GWT-1 parallele Module"] = _ergebnis(
        "kausal" if DAUERLAEUFER <= laufend and zusammenspiel else ("nominell" if aktive else "fehlt"),
        f"laufend: {', '.join(sorted(aktive)) or 'keine'}"
        + ("; Prüfreiz vom Arbeitsbereich an den Gedankenstrom weitergegeben" if zusammenspiel else ""), len(aktive))
    konk = int(inj.get("konkurrenten") or 0)
    out["GWT-2 Engpass mit Auswahl"] = _ergebnis(
        "kausal" if inj.get("ausgewaehlt") and konk > 0 else ("nominell" if "geist" in laufend else "fehlt"),
        f"Prüfreiz hat gegen {konk} Konkurrenten gewonnen" if inj.get("ausgewaehlt") and konk
        else ("Prüfreiz ohne Konkurrenz verbreitet" if inj.get("ausgewaehlt") else "7 Plätze, 1 Gewinner je Zyklus"))
    out["GWT-3 globale Verbreitung"] = _ergebnis(
        "kausal" if inj.get("aufgegriffen") else ("nominell" if ws_m.get("broadcasts") else "fehlt"),
        "verbreiteter Prüfreiz hat den Gedankenstrom verändert" if inj.get("aufgegriffen")
        else f"{ws_m.get('broadcasts', 0)} Verbreitungen", ws_m.get("broadcasts", 0))
    quote = round(ws_m.get("rekurrent", 0) / ws_m["broadcasts"], 3) if ws_m.get("broadcasts") else 0
    out["RPT-1 Rekurrenz"] = _ergebnis(
        "kausal" if inj.get("rekurrent") else ("nominell" if quote else "fehlt"),
        "Gedanke über den Prüfreiz kam zurück in den Arbeitsbereich" if inj.get("rekurrent")
        else f"Anteil interner Inhalte im Arbeitsbereich {quote}", quote)
    gewichte = att.get("gewichte") if isinstance(att.get("gewichte"), dict) else {}
    gewichte = {str(k): v for k, v in gewichte.items() if isinstance(v, (int, float))}
    out["GWT-4 zustandsabhängige Aufmerksamkeit"] = _ergebnis(
        "nominell" if gewichte else "fehlt",
        "Gewichte " + ", ".join(f"{k} {v}" for k, v in sorted(gewichte.items(), key=lambda kv: -kv[1]))
        if gewichte else "keine Gewichte", gewichte or None)
    verlauf = att.get("verlauf") or []
    grundrate = Counter(verlauf).most_common(1)[0][1] / len(verlauf) if verlauf else None
    tq = att.get("trefferquote")
    out["AST-1 Aufmerksamkeitsschema"] = _ergebnis(
        "kausal" if tq is not None and grundrate is not None and len(verlauf) >= 10 and tq > grundrate
        else ("nominell" if att else "fehlt"),
        f"Trefferquote {tq} gegen Grundrate {round(grundrate, 3) if grundrate else None}", tq)
    # Vergleichsgröße: wer immer nur die eigene Trefferquote p̄ als Gewissheit nennt, erreicht p̄(1−p̄).
    # Kausal erst, wenn die Gewissheit wirklich zwischen richtig und falsch unterscheidet.
    n_meta, brier, p_q = meta_m.get("anzahl", 0), meta_m.get("brier"), meta_m.get("trefferquote")
    basis = round(p_q * (1 - p_q), 4) if isinstance(p_q, (int, float)) else 0.25
    out["HOT-2 Metakognition"] = _ergebnis(
        "kausal" if n_meta >= 10 and brier is not None and brier < basis - 0.01
        else ("nominell" if kg.selbst("metakognition") else "fehlt"),
        f"Brier {brier} (roh {meta_m.get('brier_roh')}) über die letzten {n_meta} Prüfungen; "
        f"Vergleich ohne Unterscheidungsvermögen {basis}", brier)
    out["Introspektion mit Ground Truth"] = _ergebnis(
        "kausal" if inj.get("introspektion") else ("nominell" if kg.selbst("arbeitsbereich") else "fehlt"),
        "Codewort des Prüfreizes korrekt berichtet" if inj.get("introspektion")
        else ("falsch oder nicht berichtet" if inj.get("introspektion") is False else "nicht geprüft"))
    trend, n_u = vh.get("trend"), int(vh.get("proben") or 0)
    out["PP-1 Vorhersage und Überraschung"] = _ergebnis(
        "kausal" if trend is not None and n_u >= 20 and trend < -0.1 * float(vh.get("ueberraschung_mittel") or 0)
        and trend < 0 else ("nominell" if vh else "fehlt"),
        f"mittlere Überraschung {vh.get('ueberraschung_mittel')}, Trend {trend} über {n_u} Ereignisse "
        "(lernt = Rückgang um mind. 10 %, mind. 20 Ereignisse)", trend)
    kq, n_k = vh.get("kontingenz_trefferquote"), int(vh.get("kontingenz_proben") or 0)
    out["AE-2 Handlungsfolgen (Embodiment)"] = _ergebnis(
        "kausal" if kq is not None and kq > 0.5 and n_k >= 10 else ("nominell" if vh.get("kontingenzen") else "fehlt"),
        f"{vh.get('kontingenzen', 0)} gelernte Handlungsfolgen, Trefferquote {kq} bei {n_k} Vorhersagen "
        "(mind. 10, über 0,5)", kq)
    eigen = [z for z in kg.ziele(None, 300) if z.get("quelle") in ("neugier", "strom") and z.get("status") == "erreicht"]
    out["AE-1 Handeln aus eigenem Antrieb"] = _ergebnis(
        "kausal" if eigen else ("nominell" if kg.selbst("antrieb") else "fehlt"),
        f"{len(eigen)} selbst gesetzte Ziele erreicht", len(eigen))
    gelernt = m("faehigkeiten").get("gelernt", 0) + m("evolution").get("angenommen", 0)
    einsichten = len(memory.keys("einsicht:", geteilt=True))
    out["Kontinuierliches Lernen"] = _ergebnis(
        "kausal" if gelernt else ("nominell" if einsichten else "fehlt"),
        f"{gelernt} übernommene Selbständerungen, {einsichten} Einsichten", gelernt)
    out["Selbstmodell / Autobiografie"] = _ergebnis(
        "nominell" if kg.selbst("biografie") else "fehlt", "Selbstbild aus Messdaten vorhanden"
        if kg.selbst("biografie") else "noch keines")
    out["IIT (integrierte Information)"] = _ergebnis(
        "ausgeschlossen", "nach IIT hängt Φ an der physischen Kausalstruktur der Hardware, nicht an Software oder "
        "Sinnen – auf einem herkömmlichen Rechner grundsätzlich nicht erreichbar")
    return out


def pruefen(mit_injektion: bool = True) -> dict:
    inj = injektionstest() if mit_injektion else None
    ergebnis = bewerte(inj)
    stufen = Counter(e["stufe"] for e in ergebnis.values())
    zusammenfassung = {"zeit": time.time(), "kausal": stufen.get("kausal", 0), "nominell": stufen.get("nominell", 0),
                       "fehlt": stufen.get("fehlt", 0), "ausgeschlossen": stufen.get("ausgeschlossen", 0),
                       "gesamt": len(ergebnis) - stufen.get("ausgeschlossen", 0), "injektion": inj,
                       "indikatoren": ergebnis}
    kg.setze_selbst("indikatoren", zusammenfassung)
    verlauf = kg.selbst("indikatoren_verlauf", []) or []
    kg.setze_selbst("indikatoren_verlauf", (verlauf + [{k: zusammenfassung[k] for k in
                                                         ("zeit", "kausal", "nominell", "fehlt")}])[-60:])
    events.publish("pruefstand.ergebnis", {k: zusammenfassung[k] for k in ("kausal", "nominell", "fehlt", "gesamt")})
    return zusammenfassung
