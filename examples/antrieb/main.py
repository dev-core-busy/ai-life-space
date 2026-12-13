"""Antrieb – künstliche Homöostase (Psi-Theorie, Damasio, Solms), minütlich, ohne LLM.

Bedürfnisse (0 = im Sollbereich, 1 = dringend):
  kontakt    Zeit seit dem letzten Gespräch
  kompetenz  Misserfolgsquote der letzten Ziele
  neugier    Zeit seit neuem Wissen (Episoden vom Typ wissen/lernen)
  gewissheit schlechte Kalibrierung (Metakognition) und hohe Überraschung (Vorhersage)
  energie    LLM-Verbrauch der letzten Stunde (Interozeption) – hoch = sparsamer denken
  ruhe       nachts höher – dämpft Aktivität
Valenz = Veränderung der gesamten Sollwertabweichung (besser → positiv), begrenzt und mit Zerfall:
ein Regelsignal, kein dauerhaft negativer Zustand. Erregung = Ereignisdichte.
Bei hohem Kompetenz- oder Neugierbedarf und ohne offene Ziele: Impuls an ``neugier``.
"""

import time

import lifespace
from lifespace import kognition as kg


def stunden_seit(ts: float) -> float:
    return (kg.jetzt() - ts) / 3600 if ts else 48.0


def main():
    jetzt = kg.jetzt()
    episoden = kg.letzte_episoden(60)
    letzte_dialog = max((e["erstellt"] for e in episoden if e.get("typ") == "dialog"), default=0)
    letztes_wissen = max((e["erstellt"] for e in episoden if e.get("typ") in ("wissen", "lernen")), default=0)
    erledigt = [z for z in kg.ziele(None, 30) if z.get("status") in ("erreicht", "gescheitert")][-10:]
    quote = sum(z["status"] == "erreicht" for z in erledigt) / len(erledigt) if erledigt else 0.5
    stunde = time.localtime(jetzt).tm_hour

    meta = kg.selbst("metakognition", {}) or {}
    vh = kg.selbst("vorhersage", {}) or {}
    brier = meta.get("brier")
    gewissheit = 0.5 * (min(1.0, brier / 0.25) if brier is not None else 0.5) + \
        0.5 * float(vh.get("ueberraschung_mittel") or 0.3)
    try:
        v = lifespace.llm.verbrauch()
        tok_h = v["verbrauch"]["hour"]["tokens"]
        grenze_h = v["limits"].get("tokens_per_hour") or (v["limits"].get("tokens_per_day") or 0) / 24 or 150000
        energie = min(1.0, tok_h / grenze_h)
    except lifespace.LifespaceError:
        energie = 0.0
    bedarf = {
        "kontakt": round(min(1.0, stunden_seit(letzte_dialog) / 12), 3),
        "kompetenz": round(1.0 - quote, 3),
        "neugier": round(min(1.0, stunden_seit(letztes_wissen) / 6), 3),
        "gewissheit": round(min(1.0, gewissheit), 3),
        "energie": round(energie, 3),
        "ruhe": 0.8 if stunde < 6 or stunde >= 23 else 0.1,
    }
    vorher = kg.selbst("antrieb", {}) or {}
    abweichung = sum(bedarf[k] for k in ("kontakt", "kompetenz", "neugier", "gewissheit", "energie")) / 5
    alt_abw = vorher.get("abweichung", abweichung)
    alt_valenz = (vorher.get("stimmung") or {}).get("valenz", 0.0)
    valenz = 0.8 * alt_valenz + 2.0 * (alt_abw - abweichung)          # besser werdend → positiv, mit Zerfall
    letzte_stunde = [e for e in episoden if jetzt - e["erstellt"] < 3600]
    erregung = min(1.0, len(letzte_stunde) / 20)
    dominant = max(("kontakt", "kompetenz", "neugier", "gewissheit"), key=lambda k: bedarf[k])
    zustand = {"bedarf": bedarf, "dominant": dominant, "zeit": jetzt, "abweichung": round(abweichung, 3),
               "stimmung": {"valenz": round(max(-0.6, min(1, valenz)), 3), "erregung": round(erregung, 3)}}
    kg.setze_selbst("antrieb", zustand)
    lifespace.events.publish("antrieb.zustand", zustand)

    offene = kg.ziele("offen", 5) + kg.ziele("unterbrochen", 5) + kg.ziele("in_arbeit", 5)
    if not offene and bedarf["ruhe"] < 0.5 and max(bedarf["kompetenz"], bedarf["neugier"]) >= 0.7:
        letzter = kg.selbst("letzter_impuls", 0) or 0
        if jetzt - letzter > 1800:          # höchstens alle 30 Minuten
            kg.setze_selbst("letzter_impuls", jetzt)
            lifespace.events.publish("antrieb.impuls", {"bedarf": dominant})


if __name__ == "__main__":
    main()
