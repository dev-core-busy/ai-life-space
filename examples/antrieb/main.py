"""Antrieb – künstliche Homöostase (Psi-Theorie, Damasio, Solms), minütlich, ohne LLM.

Bedürfnisse (0 = im Sollbereich, 1 = dringend):
  kontakt    Zeit seit dem letzten Gespräch mit einem Menschen; Austausch im Verbund senkt ihn nur bis 0,5
  kompetenz  Misserfolgsquote der letzten Ziele
  wachstum   Zeit seit dem letzten Fortschritt an einem Vorhaben (erreichter Meilenstein) – neues Können statt Klein-klein
  neugier    Zeit seit neuem Wissen (Episoden vom Typ wissen/lernen)
  gewissheit schlechte Kalibrierung (Metakognition) und hohe Überraschung (Vorhersage)
  energie    Auslastung des LLM-Kontingents (Interozeption, misst der Controller) – hoch = sparsamer denken; ohne Grenze 0
  ruhe       nachts höher – dämpft Aktivität
Valenz = Veränderung der gesamten Sollwertabweichung (besser → positiv), begrenzt und mit Zerfall:
ein Regelsignal, kein dauerhaft negativer Zustand. Erregung = Ereignisdichte.
Bei hohem Kompetenz-, Neugier- oder Wachstumsbedarf und ohne offene Ziele: Impuls an ``neugier``.

0.11.38 (live: Wachstum 1,0, Kompetenz 0,9, Erregung 1,0 – ein Signal am Anschlag trägt keine Information mehr):
* Gewöhnung: ``bedarf`` ist der GEFÜHLTE Bedarf – 60 % der rohe Wert, 40 % die Abweichung vom eigenen gleitenden
  Mittel (``basis``, Zeitkonstante ``GEWOEHNUNG_H``). Ein chronischer Mangel bleibt spürbar, aber Besserung und
  Verschlechterung heben sich wieder ab. Der rohe Wert steht in ``bedarf_roh``.
* Blockade: Ist ein Bedarf roh seit ``BLOCKADE_S`` am Anschlag, war der bisherige Weg falsch – Anstoß zur Reflexion
  und ein Gedanke im Arbeitsbereich (je Bedarf höchstens alle ``BLOCKADE_ABSTAND_S``).
* Lebensfähigkeit (Interozeption, „interoceptive machine“): Rest des LLM-Tageskontingents (ohne das kann ich nicht
  denken – der Controller setzt die Grenze hart durch) und Anteil laufender Dauerläufer. Wenig davon → keine neuen
  Vorhaben (``kognition.lebensfaehig``), langsameres Denken; die Änderung geht in die Valenz ein.
* ``verlauf``: stündliche Gesamtabweichung über 7 Tage – daran prüft der Prüfstand, ob die Regelung wirkt.
"""

import math
import time

import lifespace
from lifespace import kognition as kg


KONTAKT_STUNDEN = 12       # nach so vielen Stunden ohne Austausch ist der Kontakt-Bedarf voll
VERBUND_BODEN = 0.5        # tiefer drückt Verbund-Austausch allein den Kontakt-Bedarf nicht
WACHSTUM_STUNDEN = 48      # so lange ohne Fortschritt an einem Vorhaben ist der Wachstums-Bedarf voll
REGELBAR = ("kontakt", "kompetenz", "wachstum", "neugier", "gewissheit")
GEWOEHNUNG_H = 24          # Zeitkonstante der Gewöhnung
GEWOEHNUNG_ANTEIL = 0.4
SATT = 0.95                # ab hier gilt ein Bedarf als „am Anschlag“
BLOCKADE_S = 24 * 3600
BLOCKADE_ABSTAND_S = 12 * 3600
VERLAUF_MAX = 7 * 24
DAUERLAEUFER = ("geist", "strom", "metakognition", "aufmerksamkeit", "vorhersage", "faehigkeiten")


def gefuehlt(roh: float, basis: float) -> float:
    """Gewöhnung: gemessen am eigenen Normalzustand (0,5 = wie gewohnt)."""
    relativ = max(0.0, min(1.0, 0.5 + (roh - basis)))
    return round((1 - GEWOEHNUNG_ANTEIL) * roh + GEWOEHNUNG_ANTEIL * relativ, 3)


def basis_neu(alt, roh: float, dt_s: float) -> float:
    if not isinstance(alt, (int, float)) or isinstance(alt, bool):
        return roh
    a = 1 - math.exp(-max(0.0, dt_s) / (GEWOEHNUNG_H * 3600))
    return round(alt + a * (roh - alt), 4)


def lebensfaehigkeit(verbrauch: dict | None, laufend: set[str]) -> dict:
    """Wie gut kann ich weiterbestehen und handeln? 0 = gar nicht, 1 = uneingeschränkt."""
    budget = 1.0
    if isinstance(verbrauch, dict):
        try:
            limits = verbrauch.get("limits") or {}
            tag = float((verbrauch.get("verbrauch") or {}).get("day", {}).get("tokens") or 0)
            grenze = float(limits.get("tokens_per_day") or 0)
            if not grenze and limits.get("tokens_per_hour"):
                grenze = float(limits["tokens_per_hour"]) * 24
            if grenze > 0:
                budget = max(0.0, 1.0 - tag / grenze)
        except (TypeError, ValueError, AttributeError):
            pass
    funktion = sum(n in laufend for n in DAUERLAEUFER) / len(DAUERLAEUFER)
    return {"wert": round(min(budget, funktion), 3), "budget": round(budget, 3), "funktion": round(funktion, 3)}


def erschoepfung(verbrauch: dict | None) -> float:
    """Wie viel des Kontingents ist weg (0–1)? Bis 0.12.10 galten ohne Grenze feste 150 000 Tokens je Stunde: Sobald ein Fallback ohne
    Grenze eingetragen war, hielt sich der Geist bei 12 % Auslastung für erschöpft und ließ alle eigenen Ziele liegen."""
    try:
        if "auslastung" in verbrauch:
            return max(0.0, min(1.0, zahl(verbrauch["auslastung"], 0.0)))
        grenze = verbrauch["limits"].get("tokens_per_hour") or (verbrauch["limits"].get("tokens_per_day") or 0) / 24
        return min(1.0, verbrauch["verbrauch"]["hour"]["tokens"] / grenze) if grenze else 0.0
    except (TypeError, KeyError, AttributeError):
        return 0.0


def letzter_fortschritt() -> float:
    """Zeitpunkt des jüngsten erreichten Meilensteins bzw. Vorhabens (fremdbeschreibbar: Typen prüfen)."""
    zeiten = [0.0]
    for v in kg.vorhaben(None, 30):
        zeiten.append(zeitpunkt(v.get("erreicht")))
        zeiten += [zeitpunkt(m.get("erreicht")) for m in v["meilensteine"]]
    return max(zeiten)


def stunden_seit(ts: float) -> float:
    return (kg.jetzt() - ts) / 3600 if ts else 48.0


def zeitpunkt(wert) -> float:
    try:
        return max(0.0, float(wert))
    except (TypeError, ValueError):
        return 0.0


def kontakt_bedarf(stunden_mensch: float, stunden_verbund: float) -> float:
    """Gespräch mit einem Menschen stillt den Bedarf ganz, Austausch mit einem anderen Geist im Verbund nur
    abgeschwächt: er senkt ihn höchstens auf ``VERBUND_BODEN``."""
    mensch = min(1.0, stunden_mensch / KONTAKT_STUNDEN)
    verbund = VERBUND_BODEN + (1.0 - VERBUND_BODEN) * min(1.0, stunden_verbund / KONTAKT_STUNDEN)
    return round(min(mensch, verbund), 3)


def zahl(wert, standard: float) -> float:
    return float(wert) if isinstance(wert, (int, float)) and not isinstance(wert, bool) else float(standard)


def blockaden(vorher: dict, roh: dict, jetzt: float) -> dict:
    """Seit wann steht jeder regelbare Bedarf (roh) am Anschlag? 0 = nicht."""
    alt = vorher.get("gesaettigt") if isinstance(vorher.get("gesaettigt"), dict) else {}
    return {k: ((zahl(alt.get(k), 0) or jetzt) if roh[k] >= SATT else 0) for k in REGELBAR}


NAMEN = {"kontakt": "Kontakt", "kompetenz": "Kompetenz", "wachstum": "Wachstum", "neugier": "neuem Wissen",
         "gewissheit": "Gewissheit"}


def blockade_melden(zustand: dict, jetzt: float):
    """Ein lange unerfüllter Bedarf heißt: mein bisheriger Weg funktioniert nicht – das muss ich bemerken."""
    gemeldet = zustand["blockade_gemeldet"]
    for k, seit in zustand["gesaettigt"].items():
        if not seit or jetzt - seit < BLOCKADE_S or jetzt - zahl(gemeldet.get(k), 0) < BLOCKADE_ABSTAND_S:
            continue
        gemeldet[k] = jetzt
        stunden = round((jetzt - seit) / 3600)
        lifespace.events.publish("reflexion.anstoss", {"grund": "bedarf_blockiert", "bedarf": k, "seit_h": stunden})
        lifespace.events.publish("ws.kandidat", {
            "typ": "gedanke", "salienz": 0.7, "realitaet": "schlussfolgerung",
            "inhalt": f"Mein Bedarf an {NAMEN.get(k, k)} ist seit {stunden} Stunden unerfüllt. Was ich bisher "
                      "tue, bringt mich hier nicht weiter – ich sollte einen anderen Weg wählen."})
        break                                           # höchstens eine Meldung je Lauf


def main():
    jetzt = kg.jetzt()
    episoden = kg.letzte_episoden(60)
    vorher = kg.selbst("antrieb", {}) or {}
    if not isinstance(vorher, dict):
        vorher = {}
    # Letzten Kontakt merken: viele andere Episoden schieben ein Gespräch sonst aus dem Fenster der letzten 60
    alt_kontakt = vorher.get("kontakt_zuletzt") if isinstance(vorher.get("kontakt_zuletzt"), dict) else {}
    kontakt_zuletzt = {
        art: min(jetzt, max([zeitpunkt(alt_kontakt.get(art))] +
                            [zeitpunkt(e.get("erstellt")) for e in episoden if e.get("typ") == typ]))
        for art, typ in (("mensch", "dialog"), ("verbund", "verbund"))}
    letztes_wissen = max((e["erstellt"] for e in episoden if e.get("typ") in ("wissen", "lernen")), default=0)
    erledigt = [z for z in kg.ziele(None, 30) if z.get("status") in ("erreicht", "gescheitert")][-10:]
    quote = sum(z["status"] == "erreicht" for z in erledigt) / len(erledigt) if erledigt else 0.5
    stunde = time.localtime(jetzt).tm_hour
    fortschritt = min(jetzt, letzter_fortschritt())

    meta = kg.selbst("metakognition", {}) or {}
    vh = kg.selbst("vorhersage", {}) or {}
    brier = meta.get("brier")
    gewissheit = 0.5 * (min(1.0, brier / 0.25) if brier is not None else 0.5) + \
        0.5 * float(vh.get("ueberraschung_mittel") or 0.3)
    v = None
    try:
        v = lifespace.llm.verbrauch()
        energie = erschoepfung(v)
    except lifespace.LifespaceError:
        energie = 0.0
    try:
        laufend = {p["name"] for p in lifespace.process.list() if p.get("running")}
    except lifespace.LifespaceError:
        laufend = set(DAUERLAEUFER)
    leben = lebensfaehigkeit(v, laufend)
    roh = {
        "kontakt": kontakt_bedarf(stunden_seit(kontakt_zuletzt["mensch"]), stunden_seit(kontakt_zuletzt["verbund"])),
        "kompetenz": round(1.0 - quote, 3),
        "wachstum": round(min(1.0, (kg.jetzt() - fortschritt) / 3600 / WACHSTUM_STUNDEN) if fortschritt else 1.0, 3),
        "neugier": round(min(1.0, stunden_seit(letztes_wissen) / 6), 3),
        "gewissheit": round(min(1.0, gewissheit), 3),
        "energie": round(energie, 3),
        "ruhe": 0.8 if stunde < 6 or stunde >= 23 else 0.1,
    }
    # Gewöhnung: gefühlter Bedarf relativ zum eigenen gleitenden Normalzustand
    dt = jetzt - zeitpunkt(vorher.get("zeit")) if zeitpunkt(vorher.get("zeit")) else 0.0
    alt_basis = vorher.get("basis") if isinstance(vorher.get("basis"), dict) else {}
    basis = {k: basis_neu(alt_basis.get(k), roh[k], dt) for k in REGELBAR}
    bedarf = {k: (gefuehlt(roh[k], basis[k]) if k in REGELBAR else roh[k]) for k in roh}
    abweichung = sum(bedarf[k] for k in ("kontakt", "kompetenz", "wachstum", "neugier", "gewissheit", "energie")) / 6
    abweichung_roh = sum(roh[k] for k in ("kontakt", "kompetenz", "wachstum", "neugier", "gewissheit", "energie")) / 6
    alt_abw = vorher.get("abweichung", abweichung)
    alt_abw = alt_abw if isinstance(alt_abw, (int, float)) else abweichung
    alt_valenz = (vorher.get("stimmung") or {}).get("valenz", 0.0)
    alt_leben = (vorher.get("lebensfaehigkeit") or {}).get("wert", leben["wert"]) \
        if isinstance(vorher.get("lebensfaehigkeit"), dict) else leben["wert"]
    # besser werdend → positiv, mit Zerfall; Lebensfähigkeit wiegt mit (Verlust ist spürbar)
    valenz = 0.8 * alt_valenz + 2.0 * (alt_abw - abweichung) + 1.0 * (leben["wert"] - zahl(alt_leben, leben["wert"]))
    letzte_stunde = [e for e in episoden if jetzt - e["erstellt"] < 3600]
    # Erregung als Abweichung von der gewohnten Ereignisdichte (vorher: immer 1,0 bei mehr als 20 Episoden/h)
    dichte = len(letzte_stunde)
    alt_dichte = zahl(vorher.get("dichte_basis"), dichte)
    dichte_basis = round(alt_dichte + (1 - math.exp(-max(0.0, dt) / (GEWOEHNUNG_H * 3600))) * (dichte - alt_dichte), 2)
    erregung = max(0.0, min(1.0, 0.5 + (dichte - dichte_basis) / (2 * max(dichte_basis, 5.0))))
    dominant = max(REGELBAR, key=lambda k: bedarf[k])
    gesaettigt = blockaden(vorher, roh, jetzt)
    verlauf = [p for p in (vorher.get("verlauf") if isinstance(vorher.get("verlauf"), list) else [])
               if isinstance(p, list) and len(p) == 2][-VERLAUF_MAX:]
    if not verlauf or jetzt - zeitpunkt(verlauf[-1][0]) >= 3600:
        verlauf = (verlauf + [[round(jetzt), round(abweichung_roh, 3)]])[-VERLAUF_MAX:]
    zustand = {"bedarf": bedarf, "bedarf_roh": roh, "basis": basis, "dominant": dominant, "zeit": jetzt,
               "abweichung": round(abweichung, 3), "abweichung_roh": round(abweichung_roh, 3),
               "kontakt_zuletzt": kontakt_zuletzt, "lebensfaehigkeit": leben, "gesaettigt": gesaettigt,
               "blockade_gemeldet": vorher.get("blockade_gemeldet") if isinstance(vorher.get("blockade_gemeldet"),
                                                                                  dict) else {},
               "dichte_basis": dichte_basis, "verlauf": verlauf,
               "stimmung": {"valenz": round(max(-0.6, min(1, valenz)), 3), "erregung": round(erregung, 3)}}
    blockade_melden(zustand, jetzt)
    kg.setze_selbst("antrieb", zustand)
    lifespace.events.publish("antrieb.zustand", {k: v for k, v in zustand.items() if k != "verlauf"})

    offene = kg.ziele("offen", 5) + kg.ziele("unterbrochen", 5) + kg.ziele("in_arbeit", 5)
    if not offene and bedarf["ruhe"] < 0.5 and max(bedarf["kompetenz"], bedarf["neugier"], bedarf["wachstum"]) >= 0.7:
        letzter = kg.selbst("letzter_impuls", 0) or 0
        if jetzt - letzter > 1800:          # höchstens alle 30 Minuten
            kg.setze_selbst("letzter_impuls", jetzt)
            lifespace.events.publish("antrieb.impuls", {"bedarf": dominant})


if __name__ == "__main__":
    main()
