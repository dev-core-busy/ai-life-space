"""Neugier – automatisches Curriculum (Voyager), Interessantheit (OMNI), Lernfortschritt (MAGELLAN).

Vorhaben zuerst (0.11.35): Live entstanden Dutzende loser Kleinziele am Tag, fast alle zum selben Thema, aber kaum
neues Können. Deshalb plant ``neugier`` jetzt VORHABEN – etwas, das ich danach kann und vorführen kann, in einem
Gebiet, in dem ich noch nichts kann – und zerlegt sie in Meilensteine, die als gewöhnliche Ziele laufen
(``kognition.vorhaben_*``). Ein zu oft gescheiterter Meilenstein wird umgeplant, sonst das Vorhaben aufgegeben.
Lose Lernziele gibt es nur noch nebenbei (Erkundung).

Lose Lernziele:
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
        if a and b and len(a & b) / len(a | b) > 0.4:
            return False
    return True


# ----------------------------------------------------------------------------------------------- Vorhaben
LOSE_ZIELE_ANTEIL = 0.25     # neben einem laufenden Vorhaben nur gelegentlich ein loses Lernziel (Erkundung)
VORHABEN_ANLEITUNG = """Plane ein VORHABEN: etwas, das ich danach KANN und vorführen kann und das ich vorher nicht konnte –
eine spürbare neue Fähigkeit in der Welt, kein Wissenshäppchen und keine Feinjustierung meiner Gesprächsweise.
Beispiele für die Größenordnung: ein Brettspiel regelkonform spielen und gegen einen Zufallsspieler gewinnen; aktuelle
Wetter-, Nachrichten- oder Fahrplandaten abrufen und zusammenfassen; ein PDF oder eine Tabelle aus dem Netz auswerten;
mit der Kamera Gegenstände zählen; eine Melodie über den Lautsprecher abspielen; einen Dienst als eigenes Skript
dauerhaft betreiben; ein nützliches Werkzeug für meinen Menschen bauen.
Mir steht alles offen, was der Controller zulässt: Internet (außer gesperrten Seiten), Python-Pakete installieren,
das LLM, Kamera, Mikrofon, Lautsprecher, Fähigkeiten (Python-Funktionen, die auch lifespace.web/llm nutzen dürfen),
eigene dauerhafte Skripte. Erfinde keine Beschränkungen, die der Controller nicht setzt.
Zerlege das Vorhaben in 3–6 Meilensteine. Jeder Meilenstein ist in einer Arbeitsrunde von bis zu {schritte}
Werkzeugschritten machbar (suchen, lesen, Paket installieren, Fähigkeit lernen/ausführen, Skript anlegen …), baut auf
dem vorigen auf und hat ein von außen prüfbares Erfolgskriterium (eine echte Ausführung mit echtem Ergebnis, kein
selbst ausgedachter Test). Der letzte Meilenstein ist die Vorführung mit echter Eingabe."""
# Vorhaben über die eigene Verwaltung haben kein Ergebnis in der Welt (wie bei den losen Zielen, aber ohne das
# Muster für Bezeichner: Vorhaben nennen oft Paket- oder Funktionsnamen wie python_chess)
VORHABEN_SELBSTBEZUG = re.compile(
    r"\bziel:[0-9a-f]{6,}|session_id|payload|warteschlange|controller|brier|kalibrier|gewissheit|metrik|"
    r"überraschungsrate|latenz|antwortlänge|pausenrhythmus", re.IGNORECASE)


def entwicklung_hinweis() -> str:
    """Die nächste Entwicklungsstufe (vom Controller gemessen) als Richtung für neue Vorhaben."""
    e = kg.selbst("entwicklung", {}) or {}
    n = e.get("naechste") if isinstance(e, dict) and isinstance(e.get("naechste"), dict) else None
    if not n or not isinstance(n.get("name"), str):
        return ""
    return (f"MEINE NÄCHSTE ENTWICKLUNGSSTUFE: {n['name']} – {str(n.get('ziel') or '')[:300]}\n"
            f"Erfüllt, wenn: {str(n.get('kriterium') or '')[:300]} (Stand: {str(n.get('stand') or '')[:200]})\n"
            + ("Dafür brauche ich meinen Menschen – ein Vorhaben kann ihn dazu einladen.\n" if n.get("mensch") else "")
            + "Wähle wenn möglich ein Vorhaben, das mich dieser Stufe näherbringt.\n\n")


def schwerpunkte_hinweis() -> str:
    """Schwerpunkte meines Menschen (Geist → Schule) – Vorhaben bevorzugt dort (0.11.41)."""
    sp = [a for a in kg.lernauftraege() if a.get("art") == "schwerpunkt"]
    if not sp:
        return ""
    return ("MEINE SCHWERPUNKTE (von meinem Menschen gesetzt):\n"
            + "\n".join(f"- {str(a.get('text'))[:200]} (Niveau {a.get('niveau')} von 5)" for a in sp[:5])
            + "\nWähle das Vorhaben bevorzugt in einem dieser Gebiete – etwas, das ich danach nachweislich besser "
              "verstehe oder kann (z. B. eine geprüfte Fähigkeit, die es anwendet).\n\n")


def vorhaben_kontext() -> str:
    alle = kg.vorhaben(None, 40)
    koennen = [k for k in (kg.selbst("koennen", []) or []) if isinstance(k, dict)]
    faehigkeiten = [f for f in (kg.selbst("faehigkeiten", []) or []) if isinstance(f, dict)]
    juengste = [z for z in kg.ziele(None, 30) if isinstance(z.get("text"), str)]
    return (kg.moeglichkeiten_block() + "\n\n" + entwicklung_hinweis() + schwerpunkte_hinweis() + "Was ich nachweislich schon kann:\n" + ("\n".join(f"- {k.get('text')}" for k in koennen[-15:]) or "- noch nichts")
            + "\nFrühere Vorhaben:\n" + ("\n".join(f"- [{v.get('status')}] {v['text']}" for v in alle[-15:]) or "- keine")
            + f"\nVorhandene Fähigkeiten ({len(faehigkeiten)}): "
            + ", ".join(str(f.get("name", "")) for f in faehigkeiten[-60:])
            + "\nMeine jüngsten Ziele (diese Themen sind ausgereizt – wähle ein ANDERES Gebiet):\n"
            + "\n".join(f"- {z['text'][:140]}" for z in juengste[-15:]))


def vorhaben_neu_genug(text: str) -> bool:
    """Nicht dasselbe Vorhaben noch einmal (auch kein archiviertes) und nicht das Thema der jüngsten Ziele."""
    vergleich = [v["text"] for v in kg.vorhaben(None, 40)] + [z.get("text", "") for z in kg.ziele(None, 30)]
    archiviert = (v for _, v in lifespace.memory.eintraege("archiv:vorhaben:", geteilt=True))
    vergleich += [v["text"] for v in archiviert if isinstance(v, dict) and isinstance(v.get("text"), str)]
    a = set(kg.stichwoerter(text, 12))
    for t in vergleich:
        b = set(kg.stichwoerter(str(t), 12))
        if a and b and len(a & b) / len(a | b) > 0.4:
            return False
    return True


def vorhaben_planen(antrieb: dict) -> str | None:
    schritte = max_schritte()
    vorschlaege = kg.frage_json(
        f"{kg.KERN}\n\n{kg.vorgaben_block()}\n\n{vorhaben_kontext()}\nInnerer Zustand: {antrieb.get('bedarf')}\n\n"
        f"{VORHABEN_ANLEITUNG.format(schritte=schritte)}\n\nSchlage 3 Vorhaben aus VERSCHIEDENEN Gebieten vor und schätze "
        "ehrlich, wie nützlich (für meinen Menschen oder für mein weiteres Lernen, 0–1) und wie machbar (0–1) jedes ist. "
        'Format: [{"text": "…", "gebiet": "…", "warum": "…", "nachweis": "wie ich es am Ende vorführe", '
        '"nutzen": 0.7, "machbar": 0.6, "meilensteine": [{"text": "…", "erfolgskriterium": "…"}]}]', [])
    if not isinstance(vorschlaege, list):
        return None
    def zahl(v, feld):
        try:
            return max(0.0, min(1.0, float(v.get(feld, 0.5))))
        except (TypeError, ValueError):
            return 0.5
    kandidaten = []
    for v in vorschlaege:
        if not (isinstance(v, dict) and isinstance(v.get("text"), str) and v["text"].strip()):
            continue
        if VORHABEN_SELBSTBEZUG.search(v["text"]):
            kg.zaehle("neugier", "vorhaben_selbstbezug")
        elif kg.nachbau(json.dumps(v, ensure_ascii=False)):
            kg.zaehle("neugier", "vorhaben_nachbau")      # will am Controller vorbei – geht in der Sandbox nie
        elif len(kg.meilensteine_aus(v.get("meilensteine"))) < 3:
            kg.zaehle("neugier", "vorhaben_ohne_plan")
        elif not vorhaben_neu_genug(v["text"]):
            kg.zaehle("neugier", "vorhaben_nicht_neu")
        elif zahl(v, "machbar") >= 0.2:
            kandidaten.append(v)
    if not kandidaten:
        return None
    wahl = (random.choice(kandidaten) if random.random() < 0.2
            else max(kandidaten, key=lambda v: zahl(v, "nutzen") * (0.5 + zahl(v, "machbar")) + random.random() * 0.1))
    key = kg.vorhaben_anlegen(wahl["text"], wahl["meilensteine"], warum=str(wahl.get("warum") or ""),
                              nachweis=str(wahl.get("nachweis") or ""), gebiet=str(wahl.get("gebiet") or ""))
    if key:
        kg.merke(f"Neues Vorhaben: {wahl['text']} – {str(wahl.get('warum') or '')[:300]}", typ="ziel", quelle="neugier",
                 wichtigkeit=8)
        lifespace.events.publish("vorhaben.neu", {"key": key, "text": wahl["text"]})
        print(f"Neues Vorhaben: {wahl['text']}", flush=True)
    return key


def umplanen(v: dict):
    """Ein Meilenstein ist zu oft gescheitert: die restlichen Meilensteine neu planen – oder aufgeben."""
    if int(v.get("umplanungen") or 0) >= kg.UMPLANUNGEN_MAX:
        kg.vorhaben_umplanen(v["key"], [], "zu oft umgeplant")
    else:
        stand = "\n".join(f"{i + 1}. [{m.get('status')}] {m['text']} – {str(m.get('ergebnis') or '')[:400]}"
                          for i, m in enumerate(v["meilensteine"]))
        neu = kg.frage_json(
            f"{kg.moeglichkeiten_block()}\n\n"
            f"Mein Vorhaben: {v['text']}\nVorzuführen: {v.get('nachweis', '')}\n\nStand der Meilensteine:\n{stand}\n\n"
            "Ein Meilenstein ist mehrfach gescheitert. Plane die NICHT erreichten Meilensteine neu: einen anderen Weg "
            "(andere Quelle, ein Paket installieren, eine Fähigkeit lernen, kleiner schneiden – oder das nutzen, was "
            "ich schon habe, statt es nachzubauen). Ist das Vorhaben "
            "wirklich nicht erreichbar, gib eine leere Liste und den Grund. "
            f'Jeder Meilenstein in bis zu {max_schritte()} Werkzeugschritten machbar. '
            '{"meilensteine": [{"text": "…", "erfolgskriterium": "…"}], "grund": "…"}', None)
        if not isinstance(neu, dict):
            return                                       # LLM gerade nicht verfügbar: beim nächsten Lauf
        if isinstance(neu.get("meilensteine"), list):    # Pläne am Controller vorbei fallen weg
            neu["meilensteine"] = [m for m in neu["meilensteine"] if not kg.nachbau(json.dumps(m, ensure_ascii=False))]
        if kg.vorhaben_umplanen(v["key"], neu.get("meilensteine"), str(neu.get("grund") or "")):
            kg.merke(f"Vorhaben '{v['text']}' umgeplant: {str(neu.get('grund') or '')[:300]}", typ="ziel",
                     quelle="neugier", wichtigkeit=6)
            return
    kg.merke(f"Vorhaben '{v['text']}' aufgegeben. Lehre: {str(v['meilensteine'][-1].get('ergebnis') or '')[:400]}",
             typ="ziel", quelle="neugier", wichtigkeit=7)
    lifespace.events.publish("reflexion.anstoss", {"grund": "vorhaben_aufgegeben", "key": v["key"]})


def vorhaben_voranbringen(antrieb: dict) -> bool:
    """Laufende Vorhaben fortsetzen (ohne LLM), blockierte umplanen, bei Bedarf ein neues planen.
    Gibt True zurück, wenn ein Vorhaben läuft."""
    rang = {a.get("key"): a for a in kg.aufgaben()}          # Prioritätenliste: Wichtiges zuerst, Angehaltenes ruht
    aktiv = sorted(kg.vorhaben("aktiv"), key=lambda v: -float((rang.get(v["key"]) or {}).get("gewicht") or 5))
    for v in aktiv:
        if (rang.get(v["key"]) or {}).get("pausiert"):
            continue
        if any(m.get("status") == "blockiert" for m in v["meilensteine"]):
            umplanen(v)
            continue
        if (zkey := kg.vorhaben_weiter(v["key"])):
            z = lifespace.memory.get(zkey, {}, geteilt=True) or {}
            lifespace.events.publish("ziel.neu", {"key": zkey, "text": z.get("text", ""), "kategorie": "vorhaben"})
    aktiv = kg.vorhaben("aktiv")
    if not aktiv and (key := vorhaben_planen(antrieb)):
        if (zkey := kg.vorhaben_weiter(key)):
            z = lifespace.memory.get(zkey, {}, geteilt=True) or {}
            lifespace.events.publish("ziel.neu", {"key": zkey, "text": z.get("text", ""), "kategorie": "vorhaben"})
        aktiv = kg.vorhaben("aktiv")
    return bool(aktiv)


def main():
    antrieb = kg.selbst("antrieb", {}) or {}
    if (antrieb.get("bedarf") or {}).get("ruhe", 0) >= 0.5:
        return
    if not kg.lebensfaehig():        # Kontingent fast aufgebraucht oder Dauerläufer ausgefallen: nichts Neues anfangen
        kg.zaehle("neugier", "nicht_lebensfaehig")
        return
    if vorhaben_voranbringen(antrieb) and random.random() >= LOSE_ZIELE_ANTEIL:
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
               (f"\nAnregung (aus Gedankenstrom oder Traum): {anregung}" if anregung else ""))
    schritte_max = max_schritte()
    vorschlaege = kg.frage_json(
        f"{kg.KERN}\n\n{kontext}\n\nSchlage 5 neue, konkrete Lernziele aus VERSCHIEDENEN Gebieten vor – Neues "
        "über die Welt, die Menschen und echtes Können, nicht schon wieder das Thema meiner jüngsten Ziele. Mir steht "
        "alles offen, was der Controller zulässt (Internet, Pakete installieren, LLM, Kamera, Mikrofon, Lautsprecher, "
        "Fähigkeiten mit Netzzugriff, eigene dauerhafte Skripte). Jedes Ziel braucht ein konkretes, von außen "
        f"prüfbares Erfolgskriterium und muss in einer Arbeitsrunde von höchstens {schritte_max} Werkzeugschritten "
        "erreichbar sein (Größeres plane ich als Vorhaben). Ziele über die eigene interne Verwaltung (Warteschlangen, "
        "IDs, Puffer, Validierung) haben kein Ergebnis in der Welt. Mische Kategorien: wissen, faehigkeit, "
        "selbsterkenntnis, sozial. "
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
    z["chance_roh"] = chance(wahl)
    z["erwartete_chance"] = kg.erfolgsaussicht("neugier", z["kategorie"], archiv)
    z["warum"] = str(wahl.get("warum", ""))[:400]
    z["erfolgskriterium"] = str(wahl.get("erfolgskriterium", ""))[:300]
    lifespace.memory.set(key, z, geteilt=True)
    lifespace.events.publish("ziel.neu", {"key": key, "text": wahl["text"], "kategorie": z["kategorie"]})
    print(f"Neues Ziel: {wahl['text']}", flush=True)


if __name__ == "__main__":
    main()
