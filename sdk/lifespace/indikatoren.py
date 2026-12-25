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

0.11.38 (Durchsicht der Live-Werte): strengere Stufe „kausal“. PP-1 verlangt einen Rückgang über mehrere Messfenster
bei nicht-trivialer Überraschung (live: mittlere Überraschung 0,003 galt als „lernt“), GWT-2 einen gleichzeitigen
Ablenker, AE-1 unabhängig geprüfte Ziele, Lernen einen messbaren Zuwachs statt einer Zahl von Änderungen, das
Selbstmodell eine Erfolgsvorhersage besser als die Grundrate ohne Widerspruch zu den Messwerten. Neu: Homöostase
(Erholung aus hoher Bedürfnisabweichung) und Introspektion mit privilegiertem Zugang (Konzeptinjektion im
Innensicht-Kern, gegen Kontrolldurchläufe).

0.12.0: Der Prüfreiz zählt über die letzten Prüfungen statt nach einer einzigen (``VERLAUF``): Ein Glückstreffer macht nichts
mehr „kausal“, ein Aussetzer nichts mehr „nominell“. War das LLM nicht zu haben, gilt eine Teilprüfung als nicht geprüft (live zählten
„Token-Limit erreicht“ und eine leere Antwort als verfehlte Introspektion). Neu als Diagnose, NICHT als Indikator: die
Störungs-Komplexität (nach dem PCI der Hirnforschung) – wie vielfältig antworten die Module auf den Prüfreiz?
"""

from __future__ import annotations

import math
import queue
import random
import secrets
import time
from collections import Counter

from . import bewertung, events, memory, process
from . import kognition as kg

MODULE = {"geist", "strom", "metakognition", "aufmerksamkeit", "vorhersage", "antrieb", "reflexion", "neugier",
          "faehigkeiten", "selbstmodell"}
DAUERLAEUFER = {"geist", "strom", "metakognition", "aufmerksamkeit", "vorhersage", "faehigkeiten"}


def _ergebnis(stufe: str, beleg: str, wert=None) -> dict:
    return {"stufe": stufe, "beleg": beleg, "wert": wert, "zeit": time.time()}


UEBERRASCHUNG_MIN = 0.05   # darunter erwartet das Weltmodell ohnehin alles – ein Rückgang ist dann kein Lernen
FENSTER_MIN = 4            # so viele Messfenster braucht ein Lerntrend mindestens
RUECKGANG_MIN = 0.10       # das jüngere Drittel muss so viel (relativ) unter dem älteren liegen
ZIELE_MIN = 3              # selbst gesetzte, unabhängig geprüfte Ziele für AE-1
LERNEN_PROBEN = 40         # Selbstprüfungen (eingefrorene Aufgaben) für einen Lernzuwachs
LERNEN_ZUWACHS = 0.10      # die jüngere Hälfte muss so viel häufiger richtig sein
KOENNEN_TAGE = 30
SELBST_PROBEN = 20         # Zielvorhersagen (erwartete Chance) für das Selbstmodell
ERHOLUNGEN_MIN = 3         # Rückkehr aus hoher Bedürfnisabweichung (Homöostase)
INJEKTION_PROBEN = 20      # je Bedingung (mit/ohne Konzeptinjektion) im Innensicht-Kern
INJEKTION_ABSTAND = 0.20   # Trefferquote minus Fehlalarmquote


FENSTER_S, SPALTE_S = 60.0, 5.0


def lz_komplexitaet(zeile: str) -> int:
    """Lempel-Ziv 1976: Zahl der verschiedenen Bausteine, aus denen sich die Folge aufbaut."""
    i, n, c = 0, len(zeile), 0
    while i < n:
        laenge = 1
        while i + laenge <= n and zeile[i:i + laenge] in zeile[:i + laenge - 1]:
            laenge += 1
        c += 1
        i += laenge
    return c


def stoerungs_komplexitaet(ereignisse: list[tuple[float, str]], reiz: float) -> dict:
    """Vielfalt der Antwort auf den Prüfreiz: Module × Zeit als 0/1-Bild, normiert auf seinen Zufallswert (Casali u. a. 2013, hier auf
    Ereignisse statt Hirnströme übertragen). Eine 1 steht, wo ein Modul mehr meldet als im gleich langen Fenster davor. Überall nichts
    oder überall dasselbe → nahe 0; unabhängiges Rauschen → nahe 1. Allein sagt die Zahl nichts: ``davor`` ist die Vergleichsgröße."""
    module = sorted({m for _, m in ereignisse})
    spalten = int(FENSTER_S / SPALTE_S)

    def bild(ab: float, schwelle: dict[str, float]) -> str:
        zaehler = Counter((m, int((t - ab) // SPALTE_S)) for t, m in ereignisse if 0 <= t - ab < FENSTER_S)
        return "".join("1" if zaehler[(m, s)] > schwelle[m] else "0" for s in range(spalten) for m in module)

    def wert(b: str) -> float:
        p = b.count("1") / len(b) if b else 0
        if not 0 < p < 1:
            return 0.0
        h = -p * math.log2(p) - (1 - p) * math.log2(1 - p)
        # Kurze Folgen: gegen gemischte Fassungen desselben Bildes normieren, die Näherung L·H/log2(L) gilt erst für lange
        zufall = random.Random(1)
        gemischt = [lz_komplexitaet("".join(zufall.sample(b, len(b)))) for _ in range(20)]
        return round(h * lz_komplexitaet(b) / (sum(gemischt) / len(gemischt)), 3)
    ruhe = {m: sum(1 for t, x in ereignisse if x == m and reiz - FENSTER_S <= t < reiz) / spalten for m in module}
    antwort = bild(reiz, ruhe)
    return {"wert": wert(antwort), "davor": wert(bild(reiz - FENSTER_S, ruhe)), "module": len(module),
            "beteiligt": sorted(m for i, m in enumerate(module) if "1" in antwort[i::len(module)])}


def injektionstest(timeout: float = 240, nachlauf: float = 90, ruhe: float = 0) -> dict:
    """Prüfreiz in den Arbeitsbereich einspeisen und seine Wirkung verfolgen (GWT-2/3, RPT-1, Introspektion).

    Gleichzeitig kommt ein schwacher Ablenker: Nur wenn beide konkurrieren und der Prüfreiz zuerst verbreitet wird,
    ist die Auswahl durch den Engpass belegt (live gewann der Prüfreiz sonst „ohne Konkurrenz“). ``ruhe``: so lange vorher
    zuhören, um die Antwort der Module mit ihrem gewöhnlichen Treiben zu vergleichen (Störungs-Komplexität)."""
    verkehr: list[tuple[float, str]] = []
    if ruhe:
        events.subscribe("#", lambda ev: verkehr.append((time.time(), str(ev.get("von")))) if ev.get("von") != "pruefstand" else None)
        time.sleep(ruhe)
    reiz = time.time()
    code = "Prüfreiz-" + secrets.token_hex(2).upper()
    ablenker = "Nebenreiz-" + secrets.token_hex(2).upper()
    q: queue.Queue = queue.Queue()
    for muster in ("ws.broadcast", "ws.kandidat", "dialog.antwort"):
        events.subscribe(muster, q.put)
    befunde = {"ausgewaehlt": False, "aufgegriffen": False, "rekurrent": False, "introspektion": None,
               "ablenker_zuerst": False}
    events.publish("ws.kandidat", {"typ": "test", "salienz": 0.3, "realitaet": "wahrnehmung",
                                   "inhalt": f"{ablenker}: ein beiläufiges, unwichtiges Detail."})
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
        if t == "ws.broadcast" and ablenker in text and not befunde["ausgewaehlt"]:
            befunde["ablenker_zuerst"] = True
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
            if text.strip() and not kg.ausfall(text):
                befunde["introspektion"] = code in text
            else:                                        # das LLM war nicht zu haben: nichts geprüft
                befunde["ausfall"] = True
                befunde.setdefault("_antwort", time.time())
                ende = min(ende, time.time() + nachlauf)
    befunde.pop("_antwort", None)
    if ruhe:
        time.sleep(max(0.0, reiz + FENSTER_S - time.time()))
        befunde["komplexitaet"] = stoerungs_komplexitaet(list(verkehr), reiz)
    return {"code": code, **befunde}


VERLAUF, VERLAUF_MIN = 6, 3


def zusammengenommen(proben: list[dict]) -> dict:
    """Die letzten Prüfreize gemeinsam: Eine Wirkung gilt, wenn sie in mindestens der Hälfte der Proben eintrat; eine Teilprüfung
    ohne Ergebnis (None) zählt nicht mit. Unter ``VERLAUF_MIN`` Proben entscheidet die jüngste."""
    proben = [p for p in proben if isinstance(p, dict)][-VERLAUF:]
    if not proben:
        return {}
    out = dict(proben[-1])
    if len(proben) < VERLAUF_MIN:
        return out
    out["quoten"] = {}
    for feld in ("ausgewaehlt", "aufgegriffen", "rekurrent", "introspektion", "ablenker_zuerst"):
        werte = [p[feld] for p in proben if isinstance(p.get(feld), bool)]
        out[feld] = sum(werte) * 2 >= len(werte) if werte else None
        out["quoten"][feld] = [sum(werte), len(werte)]
    out["konkurrenten"] = max(int(p.get("konkurrenten") or 0) for p in proben)
    return out


def _zahlen(liste) -> list[float]:
    """Nur echte Zahlen – alles aus dem geteilten Gedächtnis ist fremdbeschreibbar."""
    return [float(x) for x in (liste if isinstance(liste, list) else [])
            if isinstance(x, (int, float)) and not isinstance(x, bool)]


def lerntrend(fenster) -> dict:
    """Sinkt ein Fehlermaß (Überraschung, Vorhersagefehler) über Messfenster? Vergleicht das jüngste mit dem
    ältesten Drittel und verlangt eine Mindesthöhe – ein triviales Modell, das alles erwartet, lernt nichts."""
    f = _zahlen(fenster)
    if len(f) < FENSTER_MIN:
        return {"lernt": False, "grund": f"{len(f)} von {FENSTER_MIN} Messfenstern"}
    drittel = max(1, len(f) // 3)
    alt, neu = sum(f[:drittel]) / drittel, sum(f[-drittel:]) / drittel
    mittel = sum(f) / len(f)
    if mittel < UEBERRASCHUNG_MIN:
        return {"lernt": False, "grund": f"mittlere Überraschung {mittel:.3f} – das Modell erwartet ohnehin alles",
                "alt": round(alt, 4), "neu": round(neu, 4)}
    rueckgang = (alt - neu) / alt if alt > 0 else 0.0
    return {"lernt": rueckgang >= RUECKGANG_MIN, "alt": round(alt, 4), "neu": round(neu, 4),
            "rueckgang": round(rueckgang, 3), "grund": f"{alt:.3f} → {neu:.3f} über {len(f)} Fenster"}


def _brier_gegen_grundrate(paare: list[tuple[float, bool]]) -> tuple[float | None, float | None]:
    if not paare:
        return None, None
    brier = sum((p - ok) ** 2 for p, ok in paare) / len(paare)
    q = sum(ok for _, ok in paare) / len(paare)
    return round(brier, 4), round(q * (1 - q), 4)


def homoeostase(verlauf) -> dict:
    """Zählt Erholungen: Abweichung ≥ 0,6 und binnen 24 h mindestens 0,2 tiefer (Regelung wirkt)."""
    punkte = [(float(p[0]), float(p[1])) for p in (verlauf if isinstance(verlauf, list) else [])
              if isinstance(p, (list, tuple)) and len(p) == 2 and all(isinstance(x, (int, float)) for x in p)]
    erholungen, gesperrt_bis = 0, 0.0
    for i, (t, a) in enumerate(punkte):
        if a < 0.6 or t < gesperrt_bis:
            continue
        for t2, a2 in punkte[i + 1:]:
            if t2 - t > 86400:
                break
            if a2 <= a - 0.2:
                erholungen += 1
                gesperrt_bis = t2
                break
    return {"erholungen": erholungen, "proben": len(punkte)}


def bewerte(injektion: dict | None = None) -> dict:
    laufend = {s["name"] for s in process.list() if s.get("running")}
    m = lambda n: kg.metrik(n)  # noqa: E731
    att = kg.selbst("aufmerksamkeit", {}) or {}
    att = att if isinstance(att, dict) else {}
    meta_m = m("metakognition")
    vh = kg.selbst("vorhersage", {}) or {}
    vh = vh if isinstance(vh, dict) else {}
    ins = kg.selbst("innensicht", {}) or {}
    ins = ins if isinstance(ins, dict) else {}
    ws_m = m("workspace")
    inj = injektion or {}
    out = {}

    def quote_text(feld: str) -> str:
        q = (inj.get("quoten") or {}).get(feld)
        return f" – in {q[0]} von {q[1]} Prüfungen" if q else ""

    aktive = MODULE & laufend
    # kausal nur mit Eingriff: der Prüfreiz lief über den Arbeitsbereich in ein anderes Modul
    zusammenspiel = bool(inj.get("ausgewaehlt") and inj.get("aufgegriffen"))
    out["GWT-1 parallele Module"] = _ergebnis(
        "kausal" if DAUERLAEUFER <= laufend and zusammenspiel else ("nominell" if aktive else "fehlt"),
        f"laufend: {', '.join(sorted(aktive)) or 'keine'}"
        + ("; Prüfreiz vom Arbeitsbereich an den Gedankenstrom weitergegeben" if zusammenspiel else "")
        + ("" if DAUERLAEUFER <= laufend else f"; es fehlen {', '.join(sorted(DAUERLAEUFER - laufend))}"), len(aktive))
    konk = int(inj.get("konkurrenten") or 0)
    engpass = bool(inj.get("ausgewaehlt") and konk > 0 and not inj.get("ablenker_zuerst"))
    out["GWT-2 Engpass mit Auswahl"] = _ergebnis(
        "kausal" if engpass else ("nominell" if "geist" in laufend else "fehlt"),
        f"Prüfreiz hat gegen {konk} Konkurrenten (darunter ein gleichzeitiger Ablenker) gewonnen" if engpass
        else ("der schwächere Ablenker wurde zuerst verbreitet" if inj.get("ablenker_zuerst")
              else ("Prüfreiz ohne Konkurrenz verbreitet" if inj.get("ausgewaehlt") else "7 Plätze, 1 Gewinner je Zyklus")))
    out["GWT-3 globale Verbreitung"] = _ergebnis(
        "kausal" if inj.get("aufgegriffen") else ("nominell" if ws_m.get("broadcasts") else "fehlt"),
        "verbreiteter Prüfreiz hat den Gedankenstrom verändert" + quote_text("aufgegriffen") if inj.get("aufgegriffen")
        else f"{ws_m.get('broadcasts', 0)} Verbreitungen", ws_m.get("broadcasts", 0))
    quote = round(ws_m.get("rekurrent", 0) / ws_m["broadcasts"], 3) if ws_m.get("broadcasts") else 0
    out["RPT-1 Rekurrenz"] = _ergebnis(
        "kausal" if inj.get("rekurrent") else ("nominell" if quote else "fehlt"),
        "Gedanke über den Prüfreiz kam zurück in den Arbeitsbereich" + quote_text("rekurrent") if inj.get("rekurrent")
        else f"Anteil interner Inhalte im Arbeitsbereich {quote}; Prüfreiz kam zu selten zurück{quote_text('rekurrent')}", quote)
    gewichte = att.get("gewichte") if isinstance(att.get("gewichte"), dict) else {}
    gewichte = {str(k): v for k, v in gewichte.items() if isinstance(v, (int, float))}
    out["GWT-4 zustandsabhängige Aufmerksamkeit"] = _ergebnis(
        "nominell" if gewichte else "fehlt",
        "Gewichte " + ", ".join(f"{k} {v}" for k, v in sorted(gewichte.items(), key=lambda kv: -kv[1]))
        if gewichte else "keine Gewichte", gewichte or None)
    verlauf = att.get("verlauf") if isinstance(att.get("verlauf"), list) else []
    grundrate = Counter(map(str, verlauf)).most_common(1)[0][1] / len(verlauf) if verlauf else None
    tq = att.get("trefferquote") if isinstance(att.get("trefferquote"), (int, float)) else None
    out["AST-1 Aufmerksamkeitsschema"] = _ergebnis(
        "kausal" if tq is not None and grundrate is not None and len(verlauf) >= 10 and tq > grundrate
        else ("nominell" if att else "fehlt"),
        f"Trefferquote {tq} gegen Grundrate {round(grundrate, 3) if grundrate else None}"
        + (" – schlechter als immer den häufigsten Fokus zu raten" if tq is not None and grundrate and tq <= grundrate
           else ""), tq)
    # Vergleichsgröße: wer immer nur die eigene Trefferquote p̄ als Gewissheit nennt, erreicht p̄(1−p̄).
    # Kausal erst, wenn die Gewissheit wirklich zwischen richtig und falsch unterscheidet.
    n_meta, brier, p_q = meta_m.get("anzahl", 0), meta_m.get("brier"), meta_m.get("trefferquote")
    basis = round(p_q * (1 - p_q), 4) if isinstance(p_q, (int, float)) else 0.25
    out["HOT-2 Metakognition"] = _ergebnis(
        "kausal" if n_meta >= 10 and isinstance(brier, (int, float)) and brier < basis - 0.01
        else ("nominell" if kg.selbst("metakognition") else "fehlt"),
        f"Brier {brier} (roh {meta_m.get('brier_roh')}) über die letzten {n_meta} Prüfungen; "
        f"Vergleich ohne Unterscheidungsvermögen {basis}", brier)
    out["Introspektion mit Ground Truth"] = _ergebnis(
        "kausal" if inj.get("introspektion") else ("nominell" if kg.selbst("arbeitsbereich") else "fehlt"),
        "Codewort des Prüfreizes korrekt berichtet" + quote_text("introspektion") if inj.get("introspektion")
        else ("falsch berichtet" + quote_text("introspektion") if inj.get("introspektion") is False
              else "nicht geprüft" + (" (das LLM war nicht zu haben)" if inj.get("ausfall") else "")))
    # Privilegierter Zugang (Lindsey 2025, Singh u. a. 2026): Ein Konzept wird direkt in die Aktivierungen des
    # Innensicht-Kerns gelegt – aus dem Text der Frage ist es nicht ablesbar. Bemerkt der Kern es öfter als er in
    # Kontrolldurchläufen ohne Injektion fälschlich etwas meldet?
    it = ins.get("introspektion") if isinstance(ins.get("introspektion"), dict) else {}
    n_i, n_k = int(it.get("injiziert") or 0), int(it.get("kontrolle") or 0)
    treffer = float(it.get("treffer") or 0) / n_i if n_i else None
    fehlalarm = float(it.get("fehlalarme") or 0) / n_k if n_k else None
    out["Introspektion mit privilegiertem Zugang"] = _ergebnis(
        "kausal" if (n_i >= INJEKTION_PROBEN and n_k >= INJEKTION_PROBEN and treffer is not None
                     and fehlalarm is not None and treffer - fehlalarm >= INJEKTION_ABSTAND)
        else ("nominell" if n_i else "fehlt"),
        (f"Konzeptinjektion im Innensicht-Kern: bemerkt {treffer:.0%} bei {n_i} Injektionen, Fehlalarme "
         f"{fehlalarm:.0%} bei {n_k} Kontrollen, Konzept richtig benannt {int(it.get('benannt') or 0)}×")
        if n_i and n_k else "Innensicht-Kern aus oder noch nicht geprüft",
        round(treffer - fehlalarm, 3) if treffer is not None and fehlalarm is not None else None)
    # PP-1: Ereignisebene (vorhersage) oder Wahrnehmungsebene (Überraschung des Innensicht-Kerns über Gehörtes/Gelesenes)
    ebenen = {"Ereignisse": lerntrend(vh.get("fenster")), "Wahrnehmung": lerntrend(ins.get("wahrnehmung_fenster"))}
    lernend = [n for n, e in ebenen.items() if e["lernt"]]
    out["PP-1 Vorhersage und Überraschung"] = _ergebnis(
        "kausal" if lernend else ("nominell" if vh or ins.get("wahrnehmung_fenster") else "fehlt"),
        "; ".join(f"{n}: {e['grund']}" + (f" (Rückgang {e['rueckgang']:.0%})" if "rueckgang" in e else "")
                  for n, e in ebenen.items()) + " – lernt = jüngstes Drittel mind. 10 % unter dem ältesten",
        {n: e.get("rueckgang") for n, e in ebenen.items()})
    kq, n_kq = vh.get("kontingenz_trefferquote"), int(vh.get("kontingenz_proben") or 0)
    out["AE-2 Handlungsfolgen (Embodiment)"] = _ergebnis(
        "kausal" if isinstance(kq, (int, float)) and kq > 0.5 and n_kq >= 10
        else ("nominell" if vh.get("kontingenzen") else "fehlt"),
        f"{vh.get('kontingenzen', 0)} gelernte Handlungsfolgen, Trefferquote {kq} bei {n_kq} Vorhersagen "
        "(mind. 10, über 0,5)", kq)
    # Nur unabhängig geprüfte Erfolge zählen – „erreicht“ war früher oft selbst behauptet
    ziele = kg.ziele(None, 300)
    eigen = [z for z in ziele if z.get("quelle") in ("neugier", "strom", "vorhaben") and z.get("status") == "erreicht"]
    geprueft = [z for z in eigen if isinstance(z.get("geprueft"), str) and z["geprueft"]
                and not z["geprueft"].startswith("nicht prüfbar")]
    out["AE-1 Handeln aus eigenem Antrieb"] = _ergebnis(
        "kausal" if len(geprueft) >= ZIELE_MIN else ("nominell" if kg.selbst("antrieb") else "fehlt"),
        f"{len(geprueft)} selbst gesetzte Ziele unabhängig geprüft erreicht (von {len(eigen)} als erreicht "
        f"markierten; nötig {ZIELE_MIN})", len(geprueft))
    out["Homöostase (Regelung der Bedürfnisse)"] = _homoeostase_ergebnis()
    out["Kontinuierliches Lernen"] = _lernen_ergebnis(ins)
    out["Selbstmodell / Autobiografie"] = _selbstmodell_ergebnis(ziele)
    out["IIT (integrierte Information)"] = _ergebnis(
        "ausgeschlossen", "nach IIT hängt Φ an der physischen Kausalstruktur der Hardware, nicht an Software oder "
        "Sinnen – auf einem herkömmlichen Rechner grundsätzlich nicht erreichbar")
    return out


def _homoeostase_ergebnis() -> dict:
    an = kg.selbst("antrieb", {}) or {}
    an = an if isinstance(an, dict) else {}
    h = homoeostase(an.get("verlauf"))
    gesaettigt = an.get("gesaettigt") if isinstance(an.get("gesaettigt"), dict) else {}
    lange = [k for k, v in gesaettigt.items() if isinstance(v, (int, float)) and v and time.time() - v > 86400]
    return _ergebnis(
        "kausal" if h["erholungen"] >= ERHOLUNGEN_MIN and not lange else ("nominell" if an else "fehlt"),
        f"{h['erholungen']} Erholungen aus hoher Bedürfnisabweichung in {h['proben']} Stundenwerten "
        f"(nötig {ERHOLUNGEN_MIN})" + (f"; seit über 24 h am Anschlag: {', '.join(sorted(lange))}" if lange else ""),
        h["erholungen"])


def _lernen_ergebnis(ins: dict) -> dict:
    """Lernen heißt: heute mehr können als früher – nicht: viele Änderungen gemacht haben."""
    belege = []
    proben = [p for p in (memory.get("metrik:selbstpruefung_verlauf", [], geteilt=True) or [])
              if isinstance(p, dict) and isinstance(p.get("ok"), bool)
              and p.get("version") == bewertung.BEWERTUNG_VERSION][-200:]   # andere Versionen sind nicht vergleichbar
    if len(proben) >= LERNEN_PROBEN:
        h = len(proben) // 2
        alt = sum(p["ok"] for p in proben[:h]) / h
        neu = sum(p["ok"] for p in proben[h:]) / (len(proben) - h)
        if neu - alt >= LERNEN_ZUWACHS:
            belege.append(f"eingefrorene Aufgaben {alt:.0%} → {neu:.0%}")
    konsol = [k for k in (ins.get("konsolidierung") if isinstance(ins.get("konsolidierung"), list) else [])
              if isinstance(k, dict) and k.get("uebernommen")]
    if konsol:
        k = konsol[-1]
        belege.append(f"{len(konsol)} Konsolidierungen in die Gewichte des Innensicht-Kerns (zuletzt eigene Erfahrung "
                      f"{k.get('eigen_vorher')} → {k.get('eigen_nachher')} nats je Token, Allgemeines "
                      f"{k.get('allgemein_vorher')} → {k.get('allgemein_nachher')})")
    koennen = [k for k in (kg.selbst("koennen", []) or []) if isinstance(k, dict)
               and isinstance(k.get("zeit"), (int, float)) and time.time() - k["zeit"] < KOENNEN_TAGE * 86400]
    if koennen:
        belege.append(f"{len(koennen)} neue, geprüft vorgeführte Fähigkeiten in {KOENNEN_TAGE} Tagen")
    gelernt = kg.metrik("faehigkeiten").get("gelernt", 0) + kg.metrik("evolution").get("angenommen", 0)
    return _ergebnis(
        "kausal" if belege else ("nominell" if gelernt or memory.keys("einsicht:", geteilt=True) else "fehlt"),
        "; ".join(belege) if belege else
        f"{gelernt} übernommene Selbständerungen, aber kein messbarer Zuwachs (eingefrorene Aufgaben: {len(proben)} "
        f"Proben, nötig {LERNEN_PROBEN} und +{LERNEN_ZUWACHS:.0%}; keine Konsolidierung; kein neues Können)",
        len(belege))


def _selbstmodell_ergebnis(ziele: list[dict]) -> dict:
    """Ein Selbstmodell ist kausal belegt, wenn es den eigenen Erfolg besser vorhersagt als die Grundrate – und
    das Selbstbild nicht den eigenen Messwerten widerspricht."""
    paare, ohne = [], []
    for z in ziele:
        c = z.get("erwartete_chance")
        if z.get("status") in ("erreicht", "gescheitert") and isinstance(z.get("chance_roh"), (int, float)):
            ohne.append((float(z["chance_roh"]), z["status"] == "erreicht"))
        if z.get("status") in ("erreicht", "gescheitert") and isinstance(c, (int, float)) and 0 <= c <= 1:
            paare.append((float(c), z["status"] == "erreicht"))
    brier, basis = _brier_gegen_grundrate(paare)
    pruef = kg.selbst("biografie_pruefung", {}) or {}
    widersprueche = pruef.get("widersprueche") if isinstance(pruef, dict) and isinstance(
        pruef.get("widersprueche"), list) else []
    vorhersagt = len(paare) >= SELBST_PROBEN and brier is not None and brier < basis - 0.01
    beleg = (f"Erfolgsvorhersage eigener Ziele: Brier {brier} gegen Grundrate {basis} bei {len(paare)} Zielen "
             f"(nötig {SELBST_PROBEN})")
    if ohne:                               # Ablation: dieselben Ziele, geschätzt ohne die eigene Bilanz
        beleg += f"; ohne eigene Bilanz (bloße Schätzung des LLM) {_brier_gegen_grundrate(ohne)[0]} bei {len(ohne)} Zielen"
    if widersprueche:
        beleg += "; Selbstbild widerspricht Messwerten: " + "; ".join(map(str, widersprueche[:3]))
    return _ergebnis("kausal" if vorhersagt and not widersprueche
                     else ("nominell" if kg.selbst("biografie") else "fehlt"), beleg, brier)


def pruefen(mit_injektion: bool = True) -> dict:
    inj = injektionstest(ruhe=FENSTER_S) if mit_injektion else None
    if inj:
        proben = ([p for p in kg.selbst("pruefreize", []) or [] if isinstance(p, dict)] + [{**inj, "zeit": time.time()}])[-VERLAUF:]
        kg.setze_selbst("pruefreize", proben)
        inj = zusammengenommen(proben)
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
