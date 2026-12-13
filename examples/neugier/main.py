"""Neugier – automatisches Curriculum (Voyager), Interessantheit (OMNI), Lernfortschritt (MAGELLAN).

1. Nur wenn kaum offene Ziele existieren und nicht gerade Ruhezeit ist.
2. Das LLM schlägt Kandidaten vor (Kontext: Selbstbild, Fähigkeiten, Einsichten, bisherige Ziele,
   Misserfolge) – mit Kategorie und geschätzter Erfolgschance.
3. Filter: Neuheit gegenüber dem Zielarchiv (Stichwort-Überlappung), Lernbarkeit (Chance 20–80 %),
   Machbarkeit (prüfbares Erfolgskriterium, höchstens so viele Schritte wie eine Zielrunde hat, kein
   Ziel über die eigene Verwaltung – solche Ziele haben kein Ergebnis in der Welt und scheitern).
4. Auswahl nach absolutem Lernfortschritt der Kategorie (|jüngere − ältere Erfolgsquote|) plus Erkundung.
"""

import json
import random
import re
import time
from pathlib import Path

import lifespace
from lifespace import kognition as kg


def lernfortschritt(kategorie: str, archiv: list[dict]) -> float:
    z = [x for x in archiv if x.get("kategorie") == kategorie and x.get("status") in ("erreicht", "gescheitert")]
    if len(z) < 4:
        return 0.5                       # wenig Erfahrung: erkunden lohnt
    haelfte = len(z) // 2
    quote = lambda xs: sum(x["status"] == "erreicht" for x in xs) / len(xs)  # noqa: E731
    return abs(quote(z[haelfte:]) - quote(z[:haelfte]))


STRATEGIE = Path("/life-space/evolution/strategie.json")
# Ziele über die eigene Verwaltung: live scheiterten Hunderte („kalibrierung.validieren“, „ziel:… initiieren“,
# erfundene Pflichtfelder wie session_id/Payload). Sie haben kein überprüfbares Ergebnis in der Welt.
SELBSTBEZUG = re.compile(
    r"\bziel:[0-9a-f]{6,}|(?-i:\b[a-z]{4,}[._][a-z]{4,}\b)|session_id|user_ctx|payload|namespace|mandatory|"
    r"warteschlange|puffer|pipeline|controller|brier|kalibrier|gewissheit|überraschungsrate|metrik|"
    r"validierungs|initialisier|\bids?\b", re.IGNORECASE)
TEXT_MAX = 240           # längere Vorschläge sind Projekte, keine Lernziele für eine Zielrunde


def max_schritte() -> int:
    try:
        return int(json.loads(STRATEGIE.read_text()).get("max_schritte", 5))
    except (OSError, ValueError, TypeError, AttributeError):
        return 5


def machbar(v: dict, schritte_max: int) -> str | None:
    """Grund, warum ein Vorschlag nicht taugt – ``None``, wenn er machbar ist."""
    text = v["text"].strip()
    if SELBSTBEZUG.search(text):
        return "selbstbezug"
    if len(text) > TEXT_MAX:
        return "zu_gross"
    if not str(v.get("erfolgskriterium") or "").strip():
        return "nicht_pruefbar"
    try:
        schritte = int(v.get("schritte"))
    except (TypeError, ValueError):
        return "nicht_pruefbar"
    if not 1 <= schritte <= schritte_max:
        return "zu_gross"
    return None


def neu_genug(text: str, archiv: list[dict]) -> bool:
    a = set(kg.stichwoerter(text, 12))
    for z in archiv:
        b = set(kg.stichwoerter(z.get("text", ""), 12))
        if a and b and len(a & b) / len(a | b) > 0.5:
            return False
    return True


def main():
    antrieb = kg.selbst("antrieb", {}) or {}
    if (antrieb.get("bedarf") or {}).get("ruhe", 0) >= 0.5:
        return
    if sum(len(kg.ziele(s, 10)) for s in ("offen", "unterbrochen", "in_arbeit")) >= 2:
        return
    # Tagesgrenze VOR dem teuren LLM-Aufruf prüfen (sonst kostet jede Anregung ohne Wirkung)
    heute = time.strftime("%Y-%m-%d")
    if (lifespace.memory.get(f"metrik:eigene_ziele:{heute}", 0, geteilt=True) or 0) >= kg.eigene_ziele_pro_tag():
        return
    anlass = lifespace.events.trigger()
    if (anlass or {}).get("topic") == "neugier.anregung":
        # Anregungen aus dem Gedankenstrom höchstens alle 30 min (Schutz vor Ereignisketten)
        letzte = float(kg.selbst("neugier_letzte_anregung", 0) or 0)
        if time.time() - letzte < 1800:
            return
        kg.setze_selbst("neugier_letzte_anregung", time.time())
    archiv = kg.ziele(None, 200)
    daten = (anlass or {}).get("data") if isinstance((anlass or {}).get("data"), dict) else {}
    anregung = str(daten.get("text") or "") if (anlass or {}).get("topic") == "neugier.anregung" else ""
    faehigkeiten = kg.selbst("faehigkeiten", []) or []
    kontext = (f"Selbstbild: {kg.selbst('biografie', 'noch keines')}\n"
               f"Fähigkeiten: {', '.join(f.get('name', '') for f in faehigkeiten) or 'keine'}\n"
               "Einsichten:\n" + "\n".join(f"- {e['text']}" for e in kg.einsichten(8)) +
               "\nBisherige Ziele:\n" + "\n".join(f"- [{z.get('status')}] {z.get('text')}" for z in archiv[-15:]) +
               f"\nInnerer Zustand: {antrieb.get('bedarf')}" +
               (f"\nAnregung aus meinem Gedankenstrom: {anregung}" if anregung else ""))
    schritte_max = max_schritte()
    vorschlaege = kg.frage_json(
        f"{kg.KERN}\n\n{kontext}\n\nSchlage 5 neue, konkrete Lernziele vor, die mich in Richtung eines "
        "selbstständigen, verständigen Gesprächspartners weiterbringen und die ich mit meinen Werkzeugen "
        "(Websuche, Webseiten lesen, Gedächtnis, Fähigkeiten als Python-Funktionen lernen, eigene "
        "dauerhafte Skripte entwickeln) in wenigen "
        "Schritten erreichen kann. Jedes Ziel braucht ein konkretes, von außen prüfbares Erfolgskriterium "
        f"und muss in höchstens {schritte_max} Werkzeugschritten (je ein Suchen, Lesen, Merken …) erreichbar "
        "sein – keine Projekte mit mehreren Teilaufgaben. Ziele über die eigene interne Verwaltung (Warteschlangen, IDs, "
        "Puffer, Validierung) sind ausgeschlossen – es geht um die Welt, Menschen, Wissen und echtes "
        "Können. Mische Kategorien: wissen, faehigkeit, selbsterkenntnis, sozial. "
        "Schätze ehrlich die Erfolgschance (0–1). "
        'Format: [{"text": "…", "kategorie": "wissen", "warum": "…", "chance": 0.6, '
        '"erfolgskriterium": "woran ich erkenne, dass es erreicht ist", "schritte": 3}]', [])
    if not isinstance(vorschlaege, list):
        return
    def chance(v) -> float:
        try:
            return float(v.get("chance", 0.5))
        except (TypeError, ValueError):
            return 0.5
    kandidaten = []
    for v in vorschlaege:
        if not (isinstance(v, dict) and isinstance(v.get("text"), str) and v["text"].strip()):
            continue
        if grund := machbar(v, schritte_max):
            kg.zaehle("neugier", f"verworfen_{grund}")
        elif 0.2 <= chance(v) <= 0.8 and neu_genug(v["text"], archiv):
            kandidaten.append(v)
    if not kandidaten:
        kg.zaehle("neugier", "keine_kandidaten")
        return
    if random.random() < 0.2:
        wahl = random.choice(kandidaten)                     # Erkundung
    else:
        wahl = max(kandidaten, key=lambda v: lernfortschritt(str(v.get("kategorie")), archiv) + random.random() * 0.1)
    key = kg.ziel_anlegen(str(wahl["text"]), str(wahl.get("kategorie", "allgemein"))[:30], quelle="neugier")
    if key is None:
        print("Tagesgrenze für eigene Ziele erreicht.", flush=True)
        return
    z = lifespace.memory.get(key, geteilt=True)
    z["erwartete_chance"] = chance(wahl)
    z["warum"] = str(wahl.get("warum", ""))[:400]
    z["erfolgskriterium"] = str(wahl.get("erfolgskriterium", ""))[:300]
    lifespace.memory.set(key, z, geteilt=True)
    lifespace.events.publish("ziel.neu", {"key": key, "text": wahl["text"], "kategorie": z["kategorie"]})
    print(f"Neues Ziel: {wahl['text']}", flush=True)


if __name__ == "__main__":
    main()
